"""The one form a long sub-agent reply is compared in, with the runtime fabric on.

KAS cuts every string of a tool result it puts on the ACP wire (``capToolResultForWire``
in its ``dist/server/acp-server.js``, read at 0.66.173 and 0.66.179): from 30,000 UTF-16
units on, it sends the first 500, ``\\n...[truncated N chars]...\\n`` and the last 500. The
digest of that frame can never equal the digest of the whole reply ``kirocrew-core``
wrote, so each child of a long reply woke its parent once more.

So ``spawn_call_receipts.reply_digest`` hashes a long reply in this form on both ends. A
cut text is short and stays as it is, and a harness that reports the reply whole gets the
same form. It still names one call: the first child's random run id is in the head, a
``spawn_status`` read's run tag is in the tail, and the length of the rest is between them.

Imported only with the fabric on.
"""

from __future__ import annotations

#: KAS's limits, in UTF-16 units (``CHAR_THRESHOLD``, ``HEAD_PREVIEW_SIZE``,
#: ``TAIL_PREVIEW_SIZE``). If KAS changes them, a long reply's completions are delivered
#: a second time; none is lost.
_CUT_FROM = 30_000
_HEAD = 500
_TAIL = 500


def cut_as_kas(text: str) -> str:
    """*text* as KAS sends it: whole under the limit, else its head and its tail."""
    if len(text) * 2 < _CUT_FROM:
        return text
    raw = text.encode("utf-16-le", "surrogatepass")
    units = len(raw) // 2
    if units < _CUT_FROM:
        return text

    def unit(index: int) -> int:
        return int.from_bytes(raw[2 * index : 2 * index + 2], "little")

    # KAS never splits a character of two units: the half at an edge is left out.
    head, tail = _HEAD, units - _TAIL
    if 0xD800 <= unit(head - 1) <= 0xDBFF:
        head -= 1
    if 0xDC00 <= unit(tail) <= 0xDFFF:
        tail += 1
    first = raw[: 2 * head].decode("utf-16-le", "surrogatepass")
    last = raw[2 * tail :].decode("utf-16-le", "surrogatepass")
    return f"{first}\n...[truncated {tail - head} chars]...\n{last}"
