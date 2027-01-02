"""Which words of a turn the person surely typed, for a rule that must not read other text."""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.kas_approve_for_me import check_reads_whole
from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE
from kiro_crew.dashboard.chat_delivery import CHAT_BANNER_META_KEY
from kiro_crew.dashboard.chat_delivery_meta import KNOWLEDGE_ENVELOPE_META_KEY
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import TYPED_ONLY_META_KEY
from kiro_crew.dashboard.deny_override import turn_is_owners
from kiro_crew.dashboard.slot_queue_repository import TYPED_FOR_CHECK_KEY
from kiro_crew.prompt_segments import SOURCE_USER, SegmentedPrompt, segments_of
from kiro_crew.reply_language import _MAX_JUDGED_CHARS, CODE_SPANS

#: A row's ``meta`` keys for whole blocks of other text the composer put in the message.
_BLOCKS = (PASTES_META_KEY, "knowledge", KNOWLEDGE_ENVELOPE_META_KEY)


def own_words(turn: Any) -> str:
    """The words of this turn that are surely the person's typing, or ``""``.

    The composer sends one text that also holds what it added. A pasted or a knowledge block
    is known by the row's ``meta`` and leaves nothing to trust. Attachment markers, image and
    session links and the dictation note each have a ``[`` in their line, and a quoted
    message's lines start with ``>``: those lines are left out, as is the name of a prompt or
    a skill. A channel's message, a button's label and an expanded prompt give nothing,
    except the words typed beside a package's prompt.
    """
    typed = turn._from_composer and turn._message_is_typed and not turn._card_origin
    if not typed or turn._expansions_off or turn._text_injected:
        return ""
    row = turn._current_replay_message
    meta = (row.get("meta") or {}) if isinstance(row, dict) else None
    if meta is None or any(meta.get(key) for key in _BLOCKS):
        return ""
    if turn._mention_typed_words is not None:
        text = turn._mention_typed_words
    elif turn.prompt_expanded:
        return ""
    else:
        text = "".join(
            text for source, text in segments_of(turn.user_typed_message) if source == SOURCE_USER
        )
    # Code goes first and the line breaks stay: a fence is known by where its lines start.
    prose = CODE_SPANS.sub(" ", text[:_MAX_JUDGED_CHARS])
    lines = [ln for ln in prose.splitlines() if "[" not in ln and not ln.lstrip().startswith(">")]
    return "\n".join(" ".join(w for w in ln.split() if w[0] not in "@$") for ln in lines)


#: A row's ``meta`` keys of a message that holds more than the person's typing: the blocks
#: above, a quoted message, the name of the page that wrote the text, a label shown for it.
_NOT_ONLY_TYPED = (*_BLOCKS, "quote", "origin", CHAT_BANNER_META_KEY)


def asked_words(turn: Any) -> str:
    """This turn's message, word for word, when all of it is the person's typing, or ``""``.

    For the check of Approve for me, which allows a dangerous call the person asked for, so
    it is all or nothing: a line left out could be the one that says "not this". The composer
    must have said that all of it is typing (``TYPED_ONLY_META_KEY``), so text from a source
    nobody thought of does not count; the rest here holds even if it said so. Only a message
    whose sender holds the owner's turn rights (:func:`turn_is_owners`) counts. A
    ``[`` (every marker Crew or the composer writes has one) or a quoted line gives nothing.
    A retry Crew runs of a message (after a rate limit, say) counts when its text is what
    :func:`with_asked_words` kept of the prompt before it.
    """
    asked = (
        (turn._from_composer is True or turn._synthetic_recovery_turn is True)
        and turn._message_is_typed is True
        and turn._directive_user_origin is True
        and turn_is_owners(turn.slot)
    )
    written_for_them = (
        turn._card_origin
        or turn._text_injected
        or turn._outside_text
        or turn._expansions_off
        or turn._crew_log_actor != "user"
        or turn._synthetic_payload
        or turn._turn_provenance_restored
        or turn._prompt_depth
        or turn._attachments
        or turn.prompt_expanded
        or turn.skill_expanded
    )
    row = turn._current_replay_message
    meta = (row.get("meta") or {}) if isinstance(row, dict) else None
    if not asked or written_for_them or meta is None:
        return ""
    if any(meta.get(key) for key in _NOT_ONLY_TYPED):
        return ""
    # Crew's retry has a row of its own; it answers for its words below.
    if turn._from_composer is True and meta.get(TYPED_ONLY_META_KEY) is not True:
        return ""
    segments = segments_of(turn.user_typed_message)
    if len(segments) != 1 or segments[0].source != SOURCE_USER:
        return ""
    text = segments[0].text.strip()
    if "[" in text or any(line.lstrip().startswith(">") for line in text.splitlines()):
        return ""
    if turn._from_composer is not True and text != getattr(turn.slot, "_asked_words", ""):
        return ""
    return text


#: Room for what the session may still put before a prompt: the block that says a server's sign-in
#: was started (``session_handle_turn._tell_sign_in_started``).
_ADDED_LATER = " " * 2_000


def with_asked_words(turn: Any, prompt: str) -> str:
    """*prompt*, carrying :func:`asked_words` when it sends them as the person's text.

    The prompt writes some punctuation in ASCII (``_MULTIBYTE_TABLE``), so both sides are
    compared that way. Words longer than the check reads are neither sent nor kept.
    """
    words = asked_words(turn)
    slot = turn.slot
    slot._asked_words, turn._typed_for_check = "", None
    if isinstance(prompt, SegmentedPrompt):
        plain = words.translate(_MULTIBYTE_TABLE)
        sent = bool(words) and check_reads_whole(words)
        sent = sent and any(
            s == SOURCE_USER and plain in t.translate(_MULTIBYTE_TABLE) for s, t in prompt.segments
        )
        if sent:
            slot._asked_words = prompt.own_words = words
        if not check_reads_whole(_ADDED_LATER + prompt):
            turn._typed_for_check = _typed_for_check(turn, prompt, words if sent else "")
    # A retry or a Continue goes on with the turn that its queue entry names.
    before = [e[TYPED_FOR_CHECK_KEY] for e in turn._queued_entries if TYPED_FOR_CHECK_KEY in e]
    if before:
        turn._typed_for_check = before[0] if len(turn._queued_entries) == 1 else ""
    slot._typed_for_check = turn._typed_for_check
    return prompt


def _typed_for_check(turn: Any, prompt: SegmentedPrompt, words: str) -> "str | None":
    """What the person typed, for ``typed_commands.check_allows``, in a turn whose *prompt* the
    check does not read to its end: a chat's first message, also one that is edited or run again.
    That is nothing for a message with a picture or a paste in it. ``None`` where nobody asked,
    or where their own text is what makes the prompt too long."""
    if words:
        return words
    ours = _ADDED_LATER + "".join(t for source, t in prompt.segments if source != SOURCE_USER)
    return "" if turn._directive_user_origin is True and not check_reads_whole(ours) else None
