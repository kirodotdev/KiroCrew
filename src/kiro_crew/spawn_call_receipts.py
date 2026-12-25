"""Which ``spawn_sub_agents`` replies of ``kirocrew-core`` kiro-cli reported received.

A ``kirocrew-core`` the MCP gateway pooled answers into the broker, so its own
write proves nothing reached kiro-cli, and the broker may still rewrite the reply
(a spill cuts a long one to a prefix and a file path). Its relayed
``mark-collected`` therefore carries the digest of the text it wrote
(:func:`reply_digest`). On a kiro-cli session's own frames, the shared ACP parser
notes how each ``spawn_sub_agents`` call ended (:func:`note_terminal`): the digest of
a ``completed`` result's MCP text is kept under the session (:data:`ReplyKey`), and a
call whose reports disagree, or that ended otherwise, keeps nothing. The landed release of the
attempt holding a relayed mark confirms it only when the parent's own session
reported that digest (``_settle_inline``): kiro-cli then received the whole reply
unchanged. The reply names each child by its run id, so its digest names one call.
A stub's error frame for a relay it lost is not the reply, so a turn that lands on
one confirms nothing, and the completion is delivered: a duplicate, never a loss.

Process-wide, because the parser does not know the attempt a frame belongs to,
and bounded: at most :data:`RECEIPTS_CAP` replies, the oldest dropped first, each
taken by the first release that asks for it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable

from kiro_crew.edition_locks import runtime_fabric_on

#: How many reported replies, and how many calls, are kept until a release takes them.
RECEIPTS_CAP = 1024

#: Longest ACP session id or ``toolCallId`` a report is noted under.
ID_MAX_LEN = 128

_DIGEST = re.compile(r"[0-9a-f]{64}")

logger = logging.getLogger(__name__)

#: One reply: the ACP session id that reported it and the digest of its text.
ReplyKey = tuple[str, str]

_lock = threading.Lock()
_receipts: OrderedDict[ReplyKey, None] = OrderedDict()
#: (session, ``toolCallId``) -> the digest that call reported, or ``""`` when it
#: ended otherwise or its reports disagreed.
_calls: OrderedDict[tuple[str, str], str] = OrderedDict()
#: Replies, and calls, the cap dropped since a release last reported a reply drop.
_dropped_replies = 0
_dropped_calls = 0


def valid_digest(value: object) -> bool:
    """Whether *value* has the shape :func:`reply_digest` returns."""
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def reply_digest(text: str) -> str:
    """The SHA-256 of a reply's text, as both ends compute it."""
    if runtime_fabric_on():
        from kiro_crew.spawn_reply_cut_fabric import cut_as_kas  # noqa: PLC0415 -- on only

        text = cut_as_kas(text)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def note_terminal(session: str, tool_call_id: str, text: str | None) -> None:
    """kiro-cli ended *tool_call_id* in *session*: ``completed`` with MCP text *text*, or
    otherwise (``None``). A second report that differs voids the call's reply."""
    global _dropped_replies, _dropped_calls
    if not (0 < len(session) <= ID_MAX_LEN and 0 < len(tool_call_id) <= ID_MAX_LEN):
        return
    digest = reply_digest(text) if text is not None else ""
    call = (session, tool_call_id)
    with _lock:
        prior = _calls.get(call)
        if prior is not None and prior != digest:
            if prior:
                _receipts.pop((session, prior), None)
            digest = ""
        _calls[call] = digest
        _calls.move_to_end(call)
        if digest:
            _receipts[(session, digest)] = None
            _receipts.move_to_end((session, digest))
        _dropped_calls += _drop_past_cap(_calls)
        _dropped_replies += _drop_past_cap(_receipts)


def _drop_past_cap(store: OrderedDict) -> int:
    """Drop *store*'s oldest entries past :data:`RECEIPTS_CAP`; return how many."""
    dropped = 0
    while len(store) > RECEIPTS_CAP:
        store.popitem(last=False)
        dropped += 1
    return dropped


def take(keys: Iterable[ReplyKey]) -> set[ReplyKey]:
    """Those of *keys* that were reported. They are forgotten.

    A release that misses a report after the cap dropped some says so once, with
    the count: its mark may be one of them, and is revoked like any unreported one.
    """
    global _dropped_replies, _dropped_calls
    taken: set[ReplyKey] = set()
    missed = replies = calls = 0
    with _lock:
        for key in keys:
            if key in _receipts:
                del _receipts[key]
                taken.add(key)
            elif key not in taken:
                missed += 1
        if missed and _dropped_replies:
            replies, _dropped_replies = _dropped_replies, 0
            calls, _dropped_calls = _dropped_calls, 0
    if replies:
        logger.warning(
            "spawn_sub_agents receipts: %d report(s) and %d call record(s) dropped at the "
            "%d cap since the last such report; %d reply(ies) this release asked about had "
            "no report, so their children's completions are delivered",
            replies,
            calls,
            RECEIPTS_CAP,
            missed,
        )
    return taken
