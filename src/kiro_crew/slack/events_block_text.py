"""Readable text recovered from a Slack message's Block Kit blocks and attachments.

``_extract_blocks_text`` renders rich-text, section, context and table blocks to plain
lines within one character budget (``_MAX_RECOVERED_TEXT_CHARS``). On top of it,
``_extract_shared_text`` recovers a forwarded message's text from its attachments,
``_forwarded_messages`` turns each share attachment into a ``ForwardedMessage`` for the
shared untrusted-content fence (``kiro_crew.slack.format``),
``_extract_table_text`` renders pasted-spreadsheet ``table`` blocks, and
``_extract_trusted_bot_attachment_text`` recovers an admitted trusted bot's attachment
text. ``recovered_text`` puts them together for ``_route_message``, which skips it for
a message whose ``text`` is all it says (``text_is_whole``).

Split out of ``kiro_crew.slack.events``, which stays the import path and the patch
target: every name here is reached as ``kiro_crew.slack.events.<name>``, and a patch
through that facade reaches this module (``kiro_crew._facade_mirror``). Nothing here
imports the facade. New block-text recovery work goes here.
"""

from __future__ import annotations

import logging
from typing import Iterable, Iterator

from kiro_crew.row_cut import cut_text
from kiro_crew.slack.format import (
    ForwardedMessage,
    assemble_forward_message,
    count_forwarded_files,
    forwarded_files_from_slack,
)

logger = logging.getLogger("kiro_crew.slack.events")


# Maximum characters to recover from block extraction (DoS guard).
# Slack message bodies can be ~40k; 16k is a safe recovery cap for downstream processing.
_MAX_RECOVERED_TEXT_CHARS = 16000


def _string_field(element: dict, field: str) -> str:
    """Return one string field, ignoring malformed non-string scalars."""
    value = element.get(field)
    return value if isinstance(value, str) else ""


def _render_rich_text_element(el: dict) -> str:
    """Render a single rich_text inline element to plain text.

    Handles all documented Slack rich_text element types:
    text, link, emoji, user, usergroup, channel, broadcast, date.
    """
    if not isinstance(el, dict):
        return ""
    el_type = el.get("type")
    if el_type == "text":
        return _string_field(el, "text")
    if el_type == "link":
        # link: show "text (url)" if both present; else whichever exists
        text = _string_field(el, "text")
        url = _string_field(el, "url")
        if text and url:
            return f"{text} ({url})"
        return text or url
    if el_type == "emoji":
        # emoji: use :name: format; fall back to unicode if name missing
        name = _string_field(el, "name")
        if name:
            return f":{name}:"
        return _string_field(el, "unicode")
    if el_type == "user":
        user_id = _string_field(el, "user_id")
        return f"<@{user_id}>" if user_id else ""
    if el_type == "usergroup":
        usergroup_id = _string_field(el, "usergroup_id")
        return f"<!subteam^{usergroup_id}>" if usergroup_id else ""
    if el_type == "channel":
        channel_id = _string_field(el, "channel_id")
        return f"<#{channel_id}>" if channel_id else ""
    if el_type == "broadcast":
        # broadcast range: here, channel, or everyone
        range_val = _string_field(el, "range")
        return f"<!{range_val}>" if range_val else ""
    if el_type == "date":
        # date: use fallback text if present (human-readable rendering)
        return _string_field(el, "fallback")
    # Unknown element type — attempt text field, log for observability
    logger.debug("Unknown rich_text element type=%r, attempting text field", el_type)
    return _string_field(el, "text")


def _extract_blocks_text(
    blocks: object,
    limit: int = _MAX_RECOVERED_TEXT_CHARS,
    *,
    include_section_fields: bool = False,
) -> str:
    """Extract readable text from Block Kit blocks (rich_text, section, context, table).

    Returns empty string if no text can be recovered. *limit* is clamped to
    ``_MAX_RECOVERED_TEXT_CHARS``. The blocks are rendered whole (:func:`_render_blocks`)
    and cut once, so a long payload is redacted whole to find the cut, about 0.5 s for
    1 MB: a caller on the event loop runs this in a thread.
    """
    limit = min(limit, _MAX_RECOVERED_TEXT_CHARS)
    if limit <= 0:
        return ""
    return cut_text(_render_blocks(blocks, include_section_fields), limit).rstrip()


def _render_blocks(blocks: object, include_section_fields: bool = False) -> str:
    """Every line of *blocks*, uncut, with no whitespace before the first.

    Handles the common block types Slack uses for user messages and shared
    content. Defensive: never raises on malformed input.

    This is the one Block Kit renderer: forwarded-message recovery and trusted-bot
    attachment recovery both go through it.
    ``include_section_fields`` is enabled only for trusted ordinary cards;
    forwarding callers leave it off so field-only shares retain empty output.
    """
    lines: list[str] = []

    def add_line(fragments: Iterable[str], prefix: str = "") -> None:
        # Fragments that all render empty add no line.
        line = "".join(fragments)
        if line:
            lines.append(prefix + line)

    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "rich_text":
            elements = block.get("elements")
            if not isinstance(elements, list):
                continue
            for element in elements:
                if not isinstance(element, dict):
                    continue
                el_type = element.get("type")
                child_els = element.get("elements")
                if not isinstance(child_els, list):
                    continue
                if el_type == "rich_text_list":
                    # Prefix each list item with "- " to preserve list structure.
                    # (Numbered vs bulleted distinction not preserved — simple bullet.)
                    for child in child_els:
                        if not isinstance(child, dict):
                            continue
                        sub_els = child.get("elements")
                        if isinstance(sub_els, list):
                            add_line(map(_render_rich_text_element, sub_els), prefix="- ")
                elif el_type == "rich_text_quote":
                    # Quote blocks: prefix with "> "
                    add_line(map(_render_rich_text_element, child_els), prefix="> ")
                else:
                    # rich_text_section, rich_text_preformatted
                    add_line(map(_render_rich_text_element, child_els))
        elif block_type == "section":
            text_obj = block.get("text")
            if isinstance(text_obj, dict):
                add_line((_string_field(text_obj, "text"),))
            if include_section_fields:
                fields = block.get("fields")
                if isinstance(fields, list):
                    for field in fields:
                        if isinstance(field, dict):
                            add_line((_string_field(field, "text"),))
        elif block_type == "context":
            ctx_elements = block.get("elements")
            if not isinstance(ctx_elements, list):
                continue
            for el in ctx_elements:
                if isinstance(el, dict):
                    add_line((_string_field(el, "text"),))
        elif block_type == "table":
            # Pasted spreadsheet: one "a | b" line per row. A cell is raw_text
            # (its text field) or rich_text (rendered like a rich_text block).
            rows = block.get("rows")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, list):
                    add_line(_table_row_fragments(row))
    return "\n".join(lines).lstrip()


def _table_row_fragments(row: list) -> Iterator[str]:
    """Yield one table row as ``" | "``-joined cell fragments, rendering each cell lazily.

    Matches ``" | ".join(cells)`` over the row's dict cells, and yields nothing
    when every cell renders empty, so an all-blank row adds no line.
    """
    pending = ""
    seen_text = False
    first = True
    for cell in row:
        if not isinstance(cell, dict):
            continue
        if not first:
            pending += " | "
        first = False
        if cell.get("type") == "rich_text":
            text = _render_blocks([cell]).rstrip()
        else:
            text = str(cell.get("text") or "")
        if text:
            seen_text = True
            yield pending
            pending = ""
            yield text
    if seen_text and pending:
        yield pending


# Slack's generic fallback strings for messages whose content lives in blocks.
# NOTE: These are best-effort, undocumented, English-only Slack placeholder strings.
# They may change or be localized — recovery is best-effort for non-English workspaces.
# No fuzzy/structural detection is attempted (out of scope; would change behavior broadly).
_SLACK_BLOCK_FALLBACKS = frozenset(
    {
        "This message contains interactive elements.",
        "This content can't be displayed.",
    }
)


def _normalize_message_blocks(raw: list) -> list[dict]:
    """Drill into the Slack message_blocks wrapper structure.

    ``message_blocks`` is a wrapper list:
    ``[{"team":..., "channel":..., "ts":..., "message": {"blocks": [...]}}]``
    This extracts and flattens the inner blocks from each wrapper.
    """
    result: list[dict] = []
    if not isinstance(raw, list):
        return result
    for item in raw:
        if not isinstance(item, dict):
            continue
        msg = item.get("message")
        if isinstance(msg, dict):
            inner_blocks = msg.get("blocks")
            if isinstance(inner_blocks, list):
                result.extend(b for b in inner_blocks if isinstance(b, dict))
    return result


def _is_share_attachment(att: object) -> bool:
    """True for a forwarded-message attachment (``is_share``/``is_msg_unfurl``)."""
    return isinstance(att, dict) and bool(att.get("is_share") or att.get("is_msg_unfurl"))


def _has_share_attachments(event: dict) -> bool:
    """True when the event carries any forwarded-message share attachment.

    Detected whether or not top-level ``text`` is set, so a native forward that
    arrives WITH a note (the note in ``text``, the forwarded body in
    ``attachments``) is still recognized as a forward.
    """
    attachments = event.get("attachments")
    return isinstance(attachments, list) and any(_is_share_attachment(a) for a in attachments)


def _extract_share_attachment_text(att: dict) -> str:
    """Recover message text from ONE share attachment: text, then blocks, then fallback.

    ``att["blocks"]`` is already a flat block list; ``att["message_blocks"]`` is
    a wrapper list that must be normalized first. The fallback is used only when
    it is not a generic Slack placeholder.
    """
    att_text = _string_field(att, "text")
    if att_text:
        return att_text
    att_blocks = att.get("blocks")
    if isinstance(att_blocks, list) and att_blocks:
        extracted = _extract_blocks_text(att_blocks)
        if extracted:
            return extracted
    msg_blocks = att.get("message_blocks")
    if msg_blocks:
        normalized = _normalize_message_blocks(msg_blocks)
        if normalized:
            extracted = _extract_blocks_text(normalized)
            if extracted:
                return extracted
    fallback = _string_field(att, "fallback")
    if fallback and fallback not in _SLACK_BLOCK_FALLBACKS:
        return fallback
    return ""


def _extract_shared_text(event: dict) -> str:
    """Recover message text from forwarded-message attachments.

    Slack forwards carry their content in the ``attachments`` array (entries
    flagged ``is_share`` / ``is_msg_unfurl``), not in the top-level ``text``
    field. Link-unfurl attachments are excluded so pasted URLs don't leak
    preview text into the routed message body.

    When the attachment's ``text`` is empty and ``fallback`` is a generic
    Slack placeholder (e.g. "This message contains interactive elements."),
    attempts to reconstruct content from the attachment's ``blocks`` or the
    event-level ``blocks`` array.
    """
    attachments = event.get("attachments")
    if not isinstance(attachments, list):
        attachments = []
    parts: list[str] = []
    for att in attachments:
        if _is_share_attachment(att):
            extracted = _extract_share_attachment_text(att)
            if extracted:
                parts.append(extracted)
    # If attachments yielded nothing, try event-level blocks (Slack sometimes
    # puts the real content there for shared messages).
    if not parts:
        event_blocks = event.get("blocks")
        if isinstance(event_blocks, list) and event_blocks:
            extracted = _extract_blocks_text(event_blocks)
            if extracted:
                return extracted
    return "\n\n".join(part for part in parts if part).strip()


def _forwarded_messages(event: dict, *, has_note: bool) -> list[ForwardedMessage]:
    """One :class:`ForwardedMessage` per share attachment that carries text or files.

    Each forwarded message keeps its own body, files and provenance (author,
    channel, ts, permalink), and the tables in its own blocks. Event-level
    ``blocks`` belong to the owner's note when there is one (*has_note*), so
    they are read only for a note-less forward: then, when no attachment yields
    a body, the event-level recovery (``_extract_shared_text``) fills the first
    one, and event-level tables go into the first one too, inside the fence.
    """
    entries: list[tuple[dict, str]] = []
    for att in event.get("attachments") or []:
        if _is_share_attachment(att):
            body = _extract_share_attachment_text(att)
            att_tables = _extract_table_text({"blocks": att.get("blocks")})
            if att_tables and att_tables not in body:
                body = f"{body}\n\n{att_tables}" if body else att_tables
            entries.append((att, body))
    if entries and not has_note:
        if not any(body for _, body in entries):
            event_fallback = _extract_shared_text(event)
            if event_fallback:
                entries[0] = (entries[0][0], event_fallback)
        tables = _extract_table_text(event, include_attachments=False)
        if tables and not any(tables in body for _, body in entries):
            att, body = entries[0]
            entries[0] = (att, f"{body}\n\n{tables}" if body else tables)
    forwards: list[ForwardedMessage] = []
    for att, body in entries:
        files = forwarded_files_from_slack(att.get("files"))
        if not (body or files):
            continue
        forwards.append(
            ForwardedMessage(
                text=body,
                files=files,
                author_id=_string_field(att, "author_id"),
                channel=_string_field(att, "channel_id"),
                ts=_string_field(att, "ts"),
                from_url=_string_field(att, "from_url"),
                omitted_files=max(0, count_forwarded_files(att.get("files")) - len(files)),
            )
        )
    return forwards


def _extract_table_text(event: dict, *, include_attachments: bool = True) -> str:
    """Render pasted-spreadsheet ``table`` blocks of *event* and its non-link-preview attachments.

    ``include_attachments=False`` reads only the event-level ``blocks``.
    """
    blocks = event.get("blocks")
    blocks = list(blocks) if isinstance(blocks, list) else []
    for att in (event.get("attachments") or []) if include_attachments else []:
        if (
            isinstance(att, dict)
            and not att.get("from_url")
            and isinstance(att.get("blocks"), list)
        ):
            blocks.extend(att["blocks"])
    tables = [b for b in blocks if isinstance(b, dict) and b.get("type") == "table"]
    return _extract_blocks_text(tables) if tables else ""


def _extract_trusted_bot_attachment_text(event: dict) -> str:
    """Recover ordinary attachment text for an already-admitted trusted bot.

    Human messages keep the shared-message-only path so link previews never
    become routed content. Trusted bot cards prefer Slack's plain-text fallback
    and use their Block Kit text -- rendered by ``_render_blocks``, the same
    renderer the shared path uses -- only when the fallback is absent or generic.

    ``_MAX_RECOVERED_TEXT_CHARS`` bounds the whole result as a budget: each
    attachment is cut to what is left, and once the budget cannot fit another
    separator and character no later attachment is read.
    """
    attachments = event.get("attachments")
    if not isinstance(attachments, list):
        return ""
    separator = "\n\n"
    parts: list[str] = []
    remaining = _MAX_RECOVERED_TEXT_CHARS
    for attachment in attachments:
        separator_cost = len(separator) if parts else 0
        budget = remaining - separator_cost
        if budget <= 0:
            break
        if not isinstance(attachment, dict):
            continue
        if _is_share_attachment(attachment):
            continue
        full = _string_field(attachment, "fallback").strip()
        if not full or full in _SLACK_BLOCK_FALLBACKS:
            full = _render_blocks(attachment.get("blocks"), include_section_fields=True)
        if not full:
            continue
        parts.append(cut_text(full, budget).rstrip())
        # What the cut left out spends the budget too: no later attachment follows it.
        remaining -= separator_cost + min(len(full), budget)
    return separator.join(parts).strip()


def text_is_whole(event: dict) -> bool:
    """Whether *event*'s ``text`` is all it says: no attachment or table to read."""
    text = _string_field(event, "text")
    if not text or text in _SLACK_BLOCK_FALLBACKS or event.get("attachments"):
        return False
    blocks = event.get("blocks")
    blocks = blocks if isinstance(blocks, list) else []
    return not any(isinstance(b, dict) and b.get("type") == "table" for b in blocks)


def recovered_text(event: dict, from_trusted_bot: bool) -> tuple[str, str, str | None]:
    """What *event* says with its attachments and blocks read, and two views of it.

    The second is what the thread-follow check reads, the third a forward's own note.
    """
    text = _string_field(event, "text")
    # A native Slack forward carries the real body in ``attachments``
    # (``is_share`` / ``is_msg_unfurl``), not in top-level ``text``; a note typed
    # with the forward occupies ``text``. So detect share attachments whether or
    # not ``text`` is set, quarantine each forwarded body (and its file metadata)
    # in the same untrusted-content fence the message shortcut uses (XPIA
    # guard), and keep the owner's note OUTSIDE the fence as first-party intent.
    # The thread-follow "addressed to someone else" check reads what the
    # message opens with: the owner's note when there is one, else the first
    # forwarded body, never the fence framing.
    address_text = text
    # The sender's own words (a forward's note, never what it forwards): what a
    # code channel reads to decide whether the message is addressed to us. It
    # differs from address_text on purpose: in a code channel a forward with no
    # note is a hand-over to the channel's session, whoever the body mentions.
    own_text: str | None = None
    is_forward = _has_share_attachments(event)
    if is_forward:
        note = "" if text in _SLACK_BLOCK_FALLBACKS else text
        own_text = note
        forwards = _forwarded_messages(event, has_note=bool(note))
        # Event-level blocks are the note's own: its tables stay with it,
        # outside the fence, as first-party text.
        note_tables = _extract_table_text(event, include_attachments=False) if note else ""
        if note_tables and note_tables not in note:
            note = f"{note}\n\n{note_tables}"
        if forwards:
            address_text = note or forwards[0].text
            text = "\n\n".join(
                assemble_forward_message(fwd, note=note if index == 0 else "")
                for index, fwd in enumerate(forwards)
            )
        else:
            text = note
            if not text and from_trusted_bot:
                text = _extract_trusted_bot_attachment_text(event)
            address_text = text
    # Slack may also put a message's content only in event-level blocks, or set
    # text to a generic Block Kit placeholder. A positively admitted trusted bot
    # may carry card text in an ordinary attachment; keep that recovery
    # unavailable to every other sender.
    elif not text or text in _SLACK_BLOCK_FALLBACKS:
        fallback = "" if text in _SLACK_BLOCK_FALLBACKS else text
        text = _extract_shared_text(event)
        if not text and from_trusted_bot:
            text = _extract_trusted_bot_attachment_text(event)
        text = text or fallback
        address_text = text
    # Pasted tables live only in blocks: append them even when text is present.
    # A forward's tables are already placed: the note's beside it, the
    # forwarded ones inside their fence (_forwarded_messages).
    table_text = "" if is_forward else _extract_table_text(event)
    if table_text and table_text not in text:
        text = f"{text}\n\n{table_text}" if text else table_text
    return text, address_text, own_text
