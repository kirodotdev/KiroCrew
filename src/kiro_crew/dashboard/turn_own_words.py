"""Which words of a turn the person surely typed, for a rule that must not read other text."""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard.chat_delivery_meta import KNOWLEDGE_ENVELOPE_META_KEY
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY
from kiro_crew.prompt_segments import SOURCE_USER, segments_of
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
