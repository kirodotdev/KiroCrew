"""Two clauses of the owner-DM predicate that read a session's link history.

The owner-DM exemption (:func:`.target_authorization.judge_owner_dm`) admits a chat
whose audience is the configured owner alone. It judges the link the chat has NOW;
these clauses add what that link has been, so that words from any other
conversation can never be what an admitted chat is acting on:

* :func:`history_refusal` -- every shape: the session's link must have named only
  the conversation it names now. ``SessionMap`` records the first conversation a
  session's link ever named and retires the history, for good, the first time a
  write names another (``session_map_links._note_audience``). So a chat linked to a
  channel and relinked to the owner's DM, mid-turn or later, is never admitted, and
  an answer to a card posted in a thread other than the chat's current one cannot
  reach an admitted chat. A row written before the history was kept has no first
  conversation and is judged on its link alone, as before.
* :func:`slack_owner_dm_refusal` -- the dashboard-born Slack shape, which has no
  transport roster to place a DM: the thread must carry the gateway's mark
  (:mod:`kiro_crew.owner_dm_mark`), minted only when the gateway itself posted a new
  anchor in the configured owner's DM, for this session, thread and owner.

Both answer with refusals the predicate already uses, so no new wording reaches a
caller.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.messaging.link import SLACK_NAMESPACE

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: Reused verbatim from the owner-DM predicate.
NOT_VERIFIED = "the outbound mirror is not on a verified owner-DM surface"
MIRROR_ELSEWHERE = "the outbound mirror points somewhere other than this conversation"


def _history(sessions: Any, key: str) -> tuple[str, bool, str] | None:
    reader = getattr(sessions, "link_history", None)
    if not callable(reader):
        return "", False, ""
    try:
        answer = reader(key)
    except Exception:
        logger.debug("owner-DM check: link history unreadable", exc_info=True)
        return None
    # Only the store's own answer shape counts, as for the Slack thread read
    # (``delivery_containment._slack_thread_of``): a stand-in store that answers
    # something else keeps no history. A raising store is unreadable.
    if not isinstance(answer, tuple) or len(answer) != 3:
        return "", False, ""
    first, retired, mark = answer
    return (
        first if isinstance(first, str) else "",
        retired is True,
        mark if isinstance(mark, str) else "",
    )


def _identity(link: Any) -> str:
    from kiro_crew.session_map_links import audience_identity

    return audience_identity(
        str(getattr(link, "channel_type", "") or ""),
        getattr(link, "channel_id", ""),
        getattr(link, "thread_id", ""),
    )


def history_refusal(sessions: Any, key: str, link: Any) -> str:
    """Why *key*'s link history disqualifies *link*; ``""`` when it has named only it."""
    if link is None:
        return ""
    history = _history(sessions, key)
    if history is None:
        return "the session store is unreadable"
    first, retired, _mark = history
    if retired or (first and first != _identity(link)):
        return MIRROR_ELSEWHERE
    return ""


def is_slack_thread(mirror: Any, slack_thread: str) -> bool:
    """Whether the row's mirror is its Slack thread (the store synthesizes it from the row)."""
    return bool(slack_thread) and str(getattr(mirror, "channel_type", "") or "") == SLACK_NAMESPACE


def slack_owner_dm_refusal(
    state: Any,
    sessions: Any,
    key: str,
    session_key: str,
    mirror: Any,
    slack_thread: str,
    slack_channel: str,
) -> str:
    """Why a dashboard tab's Slack thread is not the owner's DM the gateway opened; ``""`` if it is.

    *key* is where the row was read; *session_key* is the session the mark was signed
    for (``effective_session_key``). The mirror row must be the Slack thread itself:
    any other row beside it is a second audience and keeps the ordinary refusal.
    """
    from kiro_crew.owner_dm_mark import verify_owner_dm_mark

    channel = str(getattr(mirror, "channel_id", "") or "")
    if (
        str(getattr(mirror, "thread_id", "") or "") != slack_thread
        or not channel
        or channel != slack_channel
    ):
        return NOT_VERIFIED
    owner = getattr(state, "owner_id", None)
    if not isinstance(owner, str) or not owner:
        return NOT_VERIFIED
    history = _history(sessions, key)
    if history is None:
        return "the session store is unreadable"
    _first, _retired, mark = history
    if not verify_owner_dm_mark(session_key, channel, slack_thread, owner, mark):
        return NOT_VERIFIED
    return history_refusal(sessions, key, mirror)
