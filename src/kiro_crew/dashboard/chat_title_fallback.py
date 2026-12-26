"""The name a chat shows when no model named it, and whether a model call can improve on it.

:func:`_fallback_title_from_messages` cuts the first user message to a title.
:func:`_is_low_signal_title` flags a title that names no topic, which earns the chat one early
refresh; :func:`_skip_settled_early_refresh` moves that refresh to a later user turn when a
SKIP already judged the rows it would read; :func:`_is_plain_fallback` tells a title that no
folder can be picked from; :func:`_only_small_talk` keeps an opener that can only earn a SKIP
from being sent at all. The titler that reads them stays in ``kiro_crew.dashboard.chat_title``.

Composed onto ``kiro_crew.dashboard.chat_title`` by :func:`kiro_crew._facade_compose.compose`,
as ``chat_title_explicit`` is: every function here runs on that module's globals and names it
as its ``__module__``, so ``chat_title`` stays the one import path and patch target. This
module imports the facade only for type checking and defines no module-level value; nothing
but ``chat_title`` imports it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_title import (
        _TITLE_OPAQUE_ID_RE,
        _TITLE_PROMPT_WINDOW,
        _TITLE_TICKET_KEY_RE,
        NEW_SESSION_TITLE,
        _ChatSlot,
        _conversation_rows,
        _counts_as_user_turn,
        _is_small_talk,
        _message_attachment_paths,
        _title_text,
        is_slack_text_row,
        redact_credentials,
        redact_exfiltration_urls,
        slack_title_text,
    )


def _fallback_title_from_messages(messages: list[dict[str, Any]], *, slack: bool = False) -> str:
    """Fallback title used only when the LLM can't title the chat: the first
    user message, cleaned and truncated to ~60 chars with an ellipsis.

    Code-fence marker lines are dropped first, so a message that opens with a
    fenced block is titled by its code ("class Solution: def …"), not "```python".
    Slack mrkdwn rows keep theirs: Slack puts code on the opener line itself.

    *slack*: the messages are a Slack conversation's, stored as Slack mrkdwn, so
    the text is read as plain text (``mrkdwn_title``) before it is cut. A row
    copied in from a Slack thread (``SLACK_TEXT_META_KEY``) is read the same way.

    Trims back to a word boundary so the cut isn't mid-word. Short messages are
    returned whole (no ellipsis). Returns ``NEW_SESSION_TITLE`` if there's no
    usable user text, so the caller always has something to show.
    """
    first, first_row = next(
        (
            (text, m)
            for m in messages
            if m.get("role") == "user"
            and (
                text := _title_text(
                    m.get("content", ""),
                    _message_attachment_paths(m),
                    strip_code_fences=not (slack or is_slack_text_row(m)),
                )
            )
        ),
        ("", None),
    )
    if slack or is_slack_text_row(first_row):
        first = slack_title_text(first)
    first, _ = redact_exfiltration_urls(first)
    first, _ = redact_credentials(first)
    first = " ".join(first.split())
    if not first:
        return NEW_SESSION_TITLE
    if len(first) <= 60:
        return first
    cut = first[:60].rstrip()
    # Trim a dangling partial word so the ellipsis reads cleanly.
    if " " in cut:
        cut = cut[: cut.rindex(" ")].rstrip()
    return f"{cut}…"


def _is_low_signal_title(
    title: str, messages: list[dict[str, Any]], *, slack: bool = False
) -> bool:
    """True when an auto title can only be restating its low-signal source.

    Decides (deterministically — no LLM call) whether a freshly locked AUTO
    title should be re-examined as soon as the first turn's transcript exists
    (see ``_TITLE_EARLY_REFRESH_MILESTONE``). Three signatures, each an echo of
    a source that named no topic:

    - the title carries a URL: the opening message was a pasted link, and the
      link is all the titler had;
    - the title carries an opaque identifier (a long digit run, e.g. a ticket
      key): "Research ticket V2371919238" names the key, not the problem;
    - the title IS the truncated-first-message fallback: the titler already
      declined to name a topic from this text. When the SKIP that locked it saw
      the reply, the refresh comes at a later user turn
      (``_skip_settled_early_refresh``).

    A false positive costs one bounded refresh call whose common outcome is a
    one-token KEEP; a false negative leaves a link as the session's name until
    the first ordinary milestone (user-turn 8, unreachable for a one-message
    session). The test is therefore biased slightly toward firing.
    """
    if _echoes_link_or_id(title):
        return True
    return title == _fallback_title_from_messages(messages, slack=slack)


def _echoes_link_or_id(title: str) -> bool:
    """True when *title* carries a URL or an opaque identifier (see ``_is_low_signal_title``)."""
    return "://" in title or "www." in title or bool(_TITLE_OPAQUE_ID_RE.search(title))


def _is_plain_fallback(title: str, messages: list[dict[str, Any]], *, slack: bool = False) -> bool:
    """Whether *title* is only the first message of *messages*, so no folder fits it.

    A link, an id or a ticket key in it can still say which folder the chat belongs in. So
    can what a chat with no user text holds, such as an attachment's name: its placeholder
    is not plain either.
    """
    return (
        title != NEW_SESSION_TITLE
        and not _echoes_link_or_id(title)
        and not _TITLE_TICKET_KEY_RE.search(title)
        and title == _fallback_title_from_messages(messages, slack=slack)
    )


def _skip_settled_early_refresh(
    slot: _ChatSlot, summary: str, seen: list[dict[str, Any]], user_count: int
) -> bool:
    """Whether the SKIP that locked the fallback *summary* already judged this turn.

    The early refresh then waits for a later user turn, which is where a chat that
    opened with a greeting states its topic. A SKIP given with the transcript in view
    answered what the refresh would ask of the same rows:
    the attempt read every conversation row of *seen* (the rows it prompted from),
    the last of them an assistant reply, and no user turn landed since (*user_count*
    is the count it started with). Never for a fallback that carries a URL or an
    opaque id, which the refresh may still rename (it renames what a title does not
    convey, where the first prompt names only a clear topic), nor for the
    placeholder a session with no user text falls back to, nor while an app is owed the
    title (``session_title_notice``): it is sent once, the title this turn's refresh leaves.
    """
    if slot.session_title_notice is not None:
        return False
    if summary == NEW_SESSION_TITLE or _echoes_link_or_id(summary):
        return False
    convo = _conversation_rows(seen)
    if not convo or len(convo) > _TITLE_PROMPT_WINDOW:
        return False
    last = convo[-1]
    if last.get("role") != "assistant" or not last.get("content"):
        return False
    return sum(1 for m in slot.messages if _counts_as_user_turn(slot, m)) == user_count


def _only_small_talk(messages: list[dict[str, Any]]) -> bool:
    """Whether every user row of *messages* only greets, thanks or says goodbye.

    Read as the prompt reads it, with attachment names substituted, so "hi" sent with a
    file is not small talk.
    """
    return all(
        _is_small_talk(
            _title_text(m.get("content", ""), _message_attachment_paths(m), substitute_labels=True)
        )
        for m in messages
        if m.get("role") == "user"
    )
