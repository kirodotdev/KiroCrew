"""The texts of a window or an app list with every credential taken out of them.

A reply shows each text on one line, cut to its limit, and may leave rows out. A credential
is known by all of it and by what stands around it: half a token, a password without its
label, or a line of a private key whose first line stood in the row above, matches nothing.
So :func:`clean_rows` finds the credentials in the texts as the app gave them, uncut and in
document order, all read together, and whatever cuts or places a text afterwards has only
cleaned ones.

Only a text changes, never which row holds it: a credential that runs over several texts
leaves its tag in each one it touches. A row's index, role and frame are not texts.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections.abc import Sequence

from kiro_crew.computer_use import policy

#: Stands for a text, or the part of it, that a credential was taken out of.
WITHHELD = "[REDACTED: credential]"
#: How much of each end of a longer text is searched, so that a document of any size costs
#: a bounded time. No reply shows as much, and no private key is as long.
END = 1_000_000
#: One credential: where it starts and ends in the text that was read, and its tag.
_Span = tuple[int, int, str]


def clean_rows(rows: Sequence[Sequence[str]]) -> list[tuple[str, ...]]:
    """*rows*, each the texts of one row in their order, with no credential in any text."""
    texts = _clean([text for row in rows for text in row])
    left = iter(texts)
    return [tuple(next(left) for _ in row) for row in rows]


def clean(text: str) -> str:
    """*text*, which is read with no other text beside it, with no credential in it."""
    return _clean([text])[0]


def ends(text: str) -> str:
    """*text*, or both ends of one too long to search. A key of the whole stands between
    them, so two texts are told apart by their middles too."""
    if len(text) <= 2 * END:
        return text
    return f"{text[:END]}\n…{text_key(text)}…\n{text[-END:]}"


def text_key(text: str) -> str:
    """What *text* is told from another by, where the text itself is not kept."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() if text else ""


def _clean(texts: list[str]) -> list[str]:
    from kiro_crew.security.redaction import _credential_redaction_plan

    document, places = _joined(texts)
    spans = _with_key_lines(document, list(_credential_redaction_plan(document)[0]))
    if spans:
        texts = _cut_out(document, places, spans)
        document, places = _joined(texts)
    redacted = policy.redact_result(document)
    if redacted == document:
        return texts
    # The installed policy knows more than the plan, and says only what is left. Each text
    # goes through it alone, and is shown only when that is what the policy leaves of it
    # among the others too: a match over several texts takes every one it touches.
    alone = [policy.redact_result(text) if text else text for text in texts]
    left, whole = _apart(redacted), _apart(_joined(alone)[0])
    return [
        WITHHELD if text and left.count(_apart(text)) < whole.count(_apart(text)) else text
        for text in alone
    ]


def _apart(text: str) -> str:
    """*text* with a line break of its own on each side of every line, to count texts in."""
    return "\n" + text.replace("\n", "\n\n") + "\n"


def _joined(texts: Sequence[str]) -> tuple[str, list[tuple[int, int]]]:
    """*texts*, each on lines of its own, and where each starts and ends in that."""
    places: list[tuple[int, int]] = []
    at = 0
    for text in texts:
        places.append((at, at + len(text)))
        at += len(text) + 1 if text else 0
    return "\n".join(text for text in texts if text), places


def _with_key_lines(document: str, spans: list[_Span]) -> list[_Span]:
    """*spans* of *document* in order and apart, with the first and last line of each
    private key they hold.

    The plan keeps those lines. One left in a row, with the other in another row or cut
    off, would mark all that a tree writes after it as the key, the next index included.
    """
    from kiro_crew.security.redaction_structured.armour import detect_armour
    from kiro_crew.security.redaction_structured.table import TABLE

    if not spans:
        return []
    hits, _opens, blocks = detect_armour(document, TABLE.armour, final=True)
    keys = blocks + [(hit.anchor, hit.end) for hit in hits]
    merged: list[_Span] = []
    for start, end, tag in sorted(spans + [(start, end, WITHHELD) for start, end in keys]):
        if merged and start < merged[-1][1]:
            first, last, kept = merged[-1]
            merged[-1] = (first, max(end, last), kept)
        else:
            merged.append((start, end, tag))
    return merged


def _cut_out(document: str, places: Sequence[tuple[int, int]], spans: Sequence[_Span]) -> list[str]:
    """The text at each of *places* in *document*, with the tag of each of *spans* there."""
    cleaned: list[str] = []
    for at, stop in places:
        pieces: list[str] = []
        for start, end, tag in spans[bisect_right(spans, at, key=lambda span: span[1]) :]:
            if start >= stop or at >= stop:
                break
            pieces += (document[at : max(at, start)], tag)
            at = end
        cleaned.append("".join((*pieces, document[at:stop])))
    return cleaned
