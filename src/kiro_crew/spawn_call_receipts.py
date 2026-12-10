"""What kiro-cli reported for each ``spawn_sub_agents`` call of ``kirocrew-core``.

A ``kirocrew-core`` the MCP gateway pooled answers into the broker, so its own
write proves nothing reached kiro-cli, and the broker may still rewrite the reply
(a spill cuts a long one to a prefix and a file path). Its relayed
``mark-collected`` therefore names the call by the harness ACP ``toolCallId`` the
gateway put in the call's caller block, with the digest of the text it wrote
(:func:`reply_digest`). On a kiro-cli session's own frames, the shared ACP parser
notes the terminal report of each such call under the session's scope and that
``toolCallId`` (:data:`CallKey`, :func:`note_terminal`): the digest of a ``completed`` result's MCP
text, or nothing for any other ending. The landed release of the attempt holding a
relayed mark confirms it only when the report for that call in the parent's own
session has the same digest (``_settle_inline``): kiro-cli then received the whole
reply unchanged, in that call. A stub's error frame for a relay it lost is not the
reply, so a turn that lands on one confirms nothing, and the completion is
delivered: a duplicate, never a loss.

Process-wide, because the parser does not know the attempt a frame belongs to,
and bounded: at most :data:`RECEIPTS_CAP` calls, the oldest dropped first, each
taken by the first release that asks for it.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable

#: How many reported calls are kept until a release takes them.
RECEIPTS_CAP = 1024

#: Longest harness ``toolCallId`` a relayed mark may name.
TOOL_CALL_ID_MAX_LEN = 128

_DIGEST = re.compile(r"[0-9a-f]{64}")

#: One call: the ACP session id that reported it and the harness ``toolCallId``.
CallKey = tuple[str, str]

_lock = threading.Lock()
#: Call -> the digest of its ``completed`` text, or ``""`` when it ended
#: otherwise or its reports disagreed.
_receipts: OrderedDict[CallKey, str] = OrderedDict()


def valid_tool_call_id(value: object) -> bool:
    """Whether *value* can be a harness ``toolCallId``: printable ASCII, no space."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= TOOL_CALL_ID_MAX_LEN
        and value.isascii()
        and value.isprintable()
        and " " not in value
    )


def valid_digest(value: object) -> bool:
    """Whether *value* has the shape :func:`reply_digest` returns."""
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def reply_digest(text: str) -> str:
    """The SHA-256 of a reply's text, as both ends compute it."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def note_terminal(key: CallKey, digest: str) -> None:
    """kiro-cli ended the call *key*: *digest* of its ``completed`` text, or ``""``.
    A second report that differs voids the first."""
    with _lock:
        if key in _receipts and _receipts[key] != digest:
            digest = ""
        _receipts[key] = digest
        _receipts.move_to_end(key)
        while len(_receipts) > RECEIPTS_CAP:
            _receipts.popitem(last=False)


def take(keys: Iterable[CallKey]) -> dict[CallKey, str]:
    """The report of each of *keys* that was noted. They are forgotten."""
    taken: dict[CallKey, str] = {}
    with _lock:
        for key in keys:
            report = _receipts.pop(key, None)
            if report is not None:
                taken[key] = report
    return taken
