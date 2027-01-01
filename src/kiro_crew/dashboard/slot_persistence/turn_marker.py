"""The turn-in-flight marker a restart reads back.

``_save_slot_to_history`` records ``turn_in_flight_generation`` and the rows the turn
is anchored to beside the transcript (``history_turn_state``) while a local turn sits
between admission and teardown, and removes both otherwise. An earlier release kept the
generation and a copy of the turn's opening row (``turn_in_flight_prompt``) on the
metadata line, and a restore still reads those. This module owns what a restore
makes of a marker that outlived its process: the bounded, field-by-field
validation of the stored copy, and the reconcile that re-appends a lost opener and
lands one interruption row at the tail. Every restore path calls the reconcile
after its window is loaded.

New rules about how a restart reads a turn it did not see finish belong here.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_delivery import (
    ATTACHMENT_LIST_MAX_ITEMS,
    ATTACHMENT_PATH_MAX_LEN,
    DELAYED_DELIVERY_META_KEY,
    normalize_send_id,
)
from kiro_crew.dashboard.state import (
    _is_turn_inject,
    is_model_unavailable_row,
    is_stop_event_row,
    is_system_notice,
    is_turn_interrupted,
    newest_first_past_file_changes_row,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot


_RESTART_INTERRUPTION_KIND = "gateway_restart_interruption"
# "app", not "gateway": the sibling relay-interruption row in
# ``_rehydrate_slot_from_history`` names the same event the same way, and the
# process name means nothing to the person reading the transcript.
_RESTART_INTERRUPTION_MSG = (
    "This turn was interrupted when the app restarted. "
    "Review the partial output above, then resume to continue."
)
# The same turn with no reply in the chat to look at: the process died before any of it
# was saved.
_RESTART_INTERRUPTION_NO_REPLY_MSG = (
    "This turn was interrupted when the app restarted. Resume to continue."
)
_CLOSE_INTERRUPTION_KIND = "chat_close_interruption"
_CLOSE_INTERRUPTION_MSG = (
    "This turn was interrupted when its chat was closed. "
    "Review the partial output above, then resume to continue."
)


def record_close_interruption(slot: _ChatSlot) -> bool:
    """Land the interruption row for a turn that closing its chat cut off.

    The same row the restart reconcile lands, with its own wording: closing a tab,
    the bulk archive and ``close_target`` all cancel a running turn, and without it
    the chat reopened from history shows the partial reply as a finished answer,
    with no notice and no Resume control. Nothing is added when the transcript
    already reads as interrupted (an unanswered opener, a trailing error) or the
    newest turn ends in the user's own Stop card. Returns whether a row was added.
    """
    if is_turn_interrupted(slot.messages) or _latest_turn_was_deliberately_stopped(slot.messages):
        return False
    # Lazy import: the persistence facade's owner-import contract forbids a
    # module-level import this facade does not already carry.
    from kiro_crew.dashboard.gateway_notice import (
        GATEWAY_NOTICE_TURN_INTERRUPTED_CLOSE,
        gateway_notice_meta,
    )

    slot.append(
        "error",
        _CLOSE_INTERRUPTION_MSG,
        "msg msg-err",
        broadcast=False,
        meta={
            "kind": _CLOSE_INTERRUPTION_KIND,
            **gateway_notice_meta(GATEWAY_NOTICE_TURN_INTERRUPTED_CLOSE),
        },
    )
    return True


def _local_turn_generation(meta: Mapping[str, object]) -> int:
    """The persisted local-turn generation, or zero when none is recorded.

    ``bool`` is an ``int`` subclass, so it is refused explicitly: the metadata
    line is an ordinary writable file, and a malformed or hand-edited value
    must never manufacture an interruption row.
    """
    stored = meta.get("turn_in_flight_generation")
    return stored if type(stored) is int and stored > 0 else 0


_LOCAL_TURN_PROMPT_ROLES = frozenset({"user", "nudge", "subagent", "inject"})
#: The row's identity (``mid``, the client's ``sendId``), its attachment lists, the
#: inject kind, the marks that say whose text the row is, and the inbox deliveries it
#: took (``session_deliver.DELIVERY_ID_META_KEY``: one id, or the list of a turn that took
#: several), which stop the inbox from delivering them again. Each mark only ever
#: narrows what a later reader does with the row (Regenerate sends a marked row as
#: context, a card's Continue keeps the card's limits), so a planted one can cost
#: a row something but never gain it anything.
_LOCAL_TURN_PROMPT_META_KEYS = (
    "mid",
    "files",
    "dirs",
    "injectKind",
    "sendId",
    DELAYED_DELIVERY_META_KEY,
    "exclude_from_recap",
    "textInjected",
    "cardOrigin",
    "slackText",
    "personAuthorityWithheld",
    "channelOrigin",
    "turnActor",
    "appLabel",
    "webhookLabel",
    "outOfMemory",
    "author",
    "inboxDeliveryId",
)
#: Marks kept only as the literal ``True`` their writers stamp.
_LOCAL_TURN_PROMPT_TRUE_MARKS = (
    DELAYED_DELIVERY_META_KEY,
    "exclude_from_recap",
    "textInjected",
    "cardOrigin",
    "slackText",
    "personAuthorityWithheld",
    "channelOrigin",
    "outOfMemory",
)
#: Marks kept as a non-empty string, bounded like the identity fields.
_LOCAL_TURN_PROMPT_LABEL_MARKS = ("turnActor", "appLabel", "webhookLabel")
#: Bounds on the opening-row copy the marker retains. The attachment bounds are
#: the send path's own (``chat_delivery.ATTACHMENT_LIST_MAX_ITEMS`` entries of
#: ``ATTACHMENT_PATH_MAX_LEN`` chars), so every row the send path accepts fits
#: the copy and a narrower local bound cannot drop an accepted opener. The
#: total is sized for ``MAX_PROMPT_BYTES`` (100 KB) plus two full attachment
#: lists plus the identity fields, so it only rejects a line that no writer of
#: this gateway produced. An out-of-bounds copy is dropped whole, never
#: truncated: the restore re-appends it as the user's own transcript row, and a
#: shortened row would misstate what they sent. A dropped copy leaves the
#: generation alone to flag the turn.
_LOCAL_TURN_PROMPT_MAX_ATTACHMENTS = ATTACHMENT_LIST_MAX_ITEMS
_LOCAL_TURN_PROMPT_MAX_FIELD_CHARS = ATTACHMENT_PATH_MAX_LEN
_LOCAL_TURN_PROMPT_MAX_BYTES = 128 * 1024 + 2 * ATTACHMENT_LIST_MAX_ITEMS * (
    ATTACHMENT_PATH_MAX_LEN + 4
)


def local_turn_prompt_within_bounds(prompt: Mapping[str, object]) -> bool:
    """Whether an opening-row copy fits the bounds the marker retains.

    Checked at retention (``_local_turn_opening_row``) so an oversize copy is
    never written, and again at restore (:func:`_local_turn_prompt`) because
    the metadata line is a writable file. ``content`` and ``author`` are bounded
    only through the serialized total; ``ts``, ``mid``, ``injectKind``, the label
    marks, each inbox delivery id and each attachment path are bounded per field, and
    those lists per count. ``sendId`` has its own shape bound (``normalize_send_id``).
    """
    ts = prompt.get("ts")
    if isinstance(ts, str) and len(ts) > _LOCAL_TURN_PROMPT_MAX_FIELD_CHARS:
        return False
    meta = prompt.get("meta")
    if isinstance(meta, Mapping):
        for key in ("mid", "injectKind", "inboxDeliveryId", *_LOCAL_TURN_PROMPT_LABEL_MARKS):
            value = meta.get(key)
            if isinstance(value, str) and len(value) > _LOCAL_TURN_PROMPT_MAX_FIELD_CHARS:
                return False
        for key in ("files", "dirs", "inboxDeliveryId"):
            value = meta.get(key)
            if isinstance(value, list):
                if len(value) > _LOCAL_TURN_PROMPT_MAX_ATTACHMENTS:
                    return False
                if any(
                    isinstance(item, str) and len(item) > _LOCAL_TURN_PROMPT_MAX_FIELD_CHARS
                    for item in value
                ):
                    return False
    try:
        size = len(json.dumps(prompt, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        return False
    return size <= _LOCAL_TURN_PROMPT_MAX_BYTES


def _local_turn_prompt(meta: Mapping[str, object]) -> dict | None:
    """The persisted copy of the in-flight turn's opening row, validated.

    Same trust boundary as :func:`_local_turn_generation`: the line is an
    ordinary writable file, so every field is re-checked rather than trusted.
    A copy that is not a dict, names a role that never opens a turn, or has
    no content is dropped. ``meta`` is reduced to the row's identity, its
    attachment lists, the inject kind, the marks that say whose text it is and the
    inbox deliveries it took (:data:`_LOCAL_TURN_PROMPT_META_KEYS`); a restored
    row must not arrive wearing a flag that grants a later reader anything, so the person-typed
    mark and every directive flag stay off it. The send id comes back so a
    writer that puts an accepted send's row back after a restart finds this one.
    """
    stored = meta.get("turn_in_flight_prompt")
    if not isinstance(stored, dict) or not local_turn_prompt_within_bounds(stored):
        return None
    role = stored.get("role")
    content = stored.get("content")
    if role not in _LOCAL_TURN_PROMPT_ROLES or not isinstance(content, str) or not content:
        return None
    raw_meta = stored.get("meta")
    kept_meta: dict = {}
    if isinstance(raw_meta, dict):
        mid = raw_meta.get("mid")
        if isinstance(mid, str) and mid:
            kept_meta["mid"] = mid
        for key in ("files", "dirs"):
            value = raw_meta.get(key)
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                kept_meta[key] = list(value)
        kind = raw_meta.get("injectKind")
        if isinstance(kind, str) and kind:
            kept_meta["injectKind"] = kind
        send_id = normalize_send_id(raw_meta.get("sendId"))
        if send_id:
            kept_meta["sendId"] = send_id
        for key in _LOCAL_TURN_PROMPT_TRUE_MARKS:
            if raw_meta.get(key) is True:
                kept_meta[key] = True
        for key in _LOCAL_TURN_PROMPT_LABEL_MARKS:
            label = raw_meta.get(key)
            if isinstance(label, str) and label:
                kept_meta[key] = label
        took = raw_meta.get("inboxDeliveryId")
        ids = took if isinstance(took, list) else [took]
        if ids and all(isinstance(item, str) and item for item in ids):
            kept_meta["inboxDeliveryId"] = took
        author = raw_meta.get("author")
        if isinstance(author, dict):
            # Lazy import: the persistence facade's owner-import contract forbids a
            # module-level import this facade does not already carry.
            from kiro_crew.shared_crew.attribution import author_stamp
            from kiro_crew.shared_crew.contracts import principal_or_unknown

            kept_meta["author"] = author_stamp(principal_or_unknown(author))
    ts = stored.get("ts")
    # No ``cls`` is read: the transcript never persists one for these roles,
    # and a JSON ``cls`` on the re-appended row would be parsed into ``meta``
    # on emit, over the identity this copy exists to carry.
    return {
        "role": role,
        "content": content,
        "ts": ts if isinstance(ts, str) else "",
        "meta": kept_meta,
    }


def _window_holds_row(
    messages: Iterable[Mapping[str, object]], prompt: Mapping[str, object]
) -> bool:
    """Whether *messages* (a window or the whole on-disk list) holds the marker's opening row.

    Matched by ``mid`` when the copy has one, which is the identity every
    other dual-writer uses; a copy without an id falls back to the row's
    ordering ``ts`` plus role, the pair ``_ChatSlot.append`` makes unique
    within one transcript.
    """
    meta = prompt.get("meta")
    mid = meta.get("mid") if isinstance(meta, dict) else None
    ts = prompt.get("ts")
    for row in messages:
        row_meta = row.get("meta")
        if mid and isinstance(row_meta, dict) and row_meta.get("mid") == mid:
            return True
        if not mid and ts and row.get("ts") == ts and row.get("role") == prompt.get("role"):
            return True
    return False


def _latest_turn_was_deliberately_stopped(messages: list[dict]) -> bool:
    """Whether the newest turn ends in the user's own Stop card.

    Same tail walk as :func:`state.is_turn_interrupted`: tool, notice and
    status rows are looked through, and the newest stop or conversational row
    decides. Read only when a local-turn marker outlived its process. The stop
    handler cancels the runner, and a shutdown landing in that same instant can
    leave the marker on disk, so the Stop card -- the user's recorded intent --
    must win over a restart-interruption row.
    """
    for message in reversed(messages):
        if is_stop_event_row(message):
            return True
        if is_system_notice(message.get("role"), message.get("meta")):
            continue
        if message.get("role") in ("user", "assistant") and message.get("content"):
            return False
    return False


def _latest_turn_shows_an_error(messages: list[dict]) -> bool:
    """Whether the newest turn already ends in an error row the person can read.

    The one shape that needs no restart row: the cut turn already says it
    failed. An unanswered opener proves the interruption to the classifier but
    shows the person nothing, so a chat cut after a tool call read as silent,
    with no reply and no error.
    """
    for message in newest_first_past_file_changes_row(messages):
        if message.get("role") == "error":
            return True
        if is_system_notice(message.get("role"), message.get("meta")):
            continue
        if message.get("role") in ("user", "assistant", "nudge", "subagent", "inject", "tool"):
            return False
    return False


def _latest_turn_left_output(messages: list[dict]) -> bool:
    """Whether the newest turn has reply text or a tool call in the chat to review."""
    for message in reversed(messages):
        role = message.get("role")
        meta = message.get("meta")
        kind = meta.get("kind") if isinstance(meta, dict) else None
        # A compaction's notice is an assistant row too.
        reply = role == "assistant" and message.get("content") and kind != "compaction"
        if role == "tool" or reply:
            return True
        if role in ("user", "nudge", "subagent") or (role == "inject" and _is_turn_inject(meta)):
            return False
    return False


def _latest_turn_settled_by_refused_model(messages: list[dict]) -> bool:
    """Whether the newest turn ends in the card a refused model's spent ladder leaves.

    A tail walk that stops at the first row a later turn could have written. That
    card settles the turn (see ``state.is_model_unavailable_row``), so a marker that outlived
    the process after the card was written must not land an interruption row
    that offers Resume to the same refused model.
    """
    for message in reversed(messages):
        if is_model_unavailable_row(message):
            return True
        if is_system_notice(message.get("role"), message.get("meta")):
            continue
        # Any row a later turn writes ends the walk: a newer opener (a user row,
        # a monitor nudge, a drained sub-agent completion, an inject) or its work (assistant text, a tool row)
        # belongs to a turn the card did not settle.
        if message.get("role") in ("user", "assistant", "nudge", "subagent", "inject", "tool"):
            return False
    return False


def _reconcile_local_turn_marker(
    slot: _ChatSlot,
    generation: int,
    prompt: Mapping[str, object] | None = None,
    *,
    persisted: Iterable[Mapping[str, object]] | None = None,
    anchor: object = None,
) -> bool:
    """Turn a local-turn marker that outlived its process into the interruption row.

    *anchor* names the rows a turn kept in ``history_turn_state`` belongs to. When
    they say the turn is over, or ran in another copy of this transcript, nothing
    is added and only the marker is cleared. A marker an earlier release left on the
    metadata line has no anchor; it may carry *prompt* instead.

    Returns whether a marker was present, so the startup restore can avoid
    layering the remote-relay notice on top of metadata that claims both kinds
    of execution. Call it only after the whole window is loaded and
    ``_disk_window_len`` is set: rows are appended past that boundary so the
    next save writes them rather than counting them as already on disk.

    The marker says a turn was admitted and never reached teardown, which the
    transcript alone cannot show -- partial assistant prose followed by
    finished tool rows is shape-identical to a clean answer. Rows ride the
    periodic flush, so the opening row itself may be missing: when the marker
    carries a copy (*prompt*) and no row with its identity is on disk, the
    copy is appended first. *persisted* is EVERY on-disk row of the session,
    not the loaded window: a long turn can push its own opener past the
    window bound into the frozen prefix, and a check against the window alone
    would append a duplicate that the next save then writes for good. Callers
    that hold only the window pass nothing and the window is searched. Only
    then is the tail judged: when the newest turn already ends in an error row
    no second row is needed; when it ends in the user's own Stop card, that
    intent wins. Otherwise one ``error`` row lands at the tail so the
    classifier, composer and sidebar agree. An unanswered opener gets the row
    too: it proves the interruption to the classifier, but a person reading
    the chat saw no reply and no error.

    Every window save rewrites the window from its first row, so a lost
    opener implies every row after it is lost too and the tail is where it
    belongs. The runtime marker starts clear and the slot is marked dirty even
    when no row was appended, so the next save omits the slot-owned keys. A
    second restart before that save re-runs this decision from the same bytes
    and cannot accumulate rows.
    """
    if generation <= 0:
        return False
    named: Mapping[str, object] = anchor if isinstance(anchor, Mapping) else {}
    if named:
        # Lazy import, as below.
        from kiro_crew import history_turn_state

        if not history_turn_state.anchor_holds(
            named, slot.messages if persisted is None else persisted
        ):
            # The next save removes it.
            slot._dirty = True
            return False
    elif prompt is not None:
        meta = prompt.get("meta")
        named = {"ts": prompt.get("ts"), "mid": meta.get("mid") if isinstance(meta, dict) else ""}
    # The dispatcher's evidence, kept past the clear below for a reader that runs
    # later (a code channel's restart resume): the cut turn's generation and the
    # identity of the row the turn was started from, when the marker names one.
    slot._restored_turn_marker = {
        "generation": generation,
        "ts": str(named.get("ts") or ""),
        "mid": str(named.get("mid") or ""),
    }
    if prompt is not None and not _window_holds_row(
        slot.messages if persisted is None else persisted, prompt
    ):
        prompt_meta = prompt.get("meta")
        role = str(prompt["role"])
        slot.append(
            role,
            str(prompt["content"]),
            # The loader's own default for a row whose ``cls`` is not on disk.
            "msg msg-u" if role == "user" else "msg msg-a",
            str(prompt.get("ts") or ""),
            broadcast=False,
            meta=dict(prompt_meta) if isinstance(prompt_meta, dict) and prompt_meta else None,
        )
    if (
        not _latest_turn_shows_an_error(slot.messages)
        and not _latest_turn_was_deliberately_stopped(slot.messages)
        and not _latest_turn_settled_by_refused_model(slot.messages)
    ):
        # Lazy import: the persistence facade's owner-import contract forbids a
        # module-level import this facade does not already carry.
        from kiro_crew.dashboard.gateway_notice import (
            GATEWAY_NOTICE_TURN_INTERRUPTED_RESTART,
            gateway_notice_meta,
        )

        partial = _latest_turn_left_output(slot.messages)
        slot.append(
            "error",
            _RESTART_INTERRUPTION_MSG if partial else _RESTART_INTERRUPTION_NO_REPLY_MSG,
            "msg msg-err",
            broadcast=False,
            meta={
                "kind": _RESTART_INTERRUPTION_KIND,
                **gateway_notice_meta(
                    GATEWAY_NOTICE_TURN_INTERRUPTED_RESTART, **({} if partial else {"partial": 0})
                ),
            },
        )
    slot._turn_in_flight_generation = 0
    slot._turn_in_flight_prompt = None
    slot._turn_in_flight_anchor = None
    slot._dirty = True
    return True
