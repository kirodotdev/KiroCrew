"""Keep the text a canvas read masked when its owner saves over the masked copy.

The detail read masks every credential value in a canvas (``_serialize``), so the
page holds placeholders where the stored document holds the values, and an
autosave sends the whole document back. :func:`restore_masked_values` puts each
hidden value back where the save still carries its placeholder, so the owner can
edit, move and delete around masked text, and delete a masked value by deleting
its placeholder, without the browser ever receiving the value.

A value goes back only where the pairing of placeholder and value is certain.
Identical placeholders carry no identity, so a text that still carries
placeholders must carry exactly as many as it did, with the text between each
two of them unchanged; only the text before the first and after the last may
change, and only while those words fit no other hidden note's at least as well
as the text's own. Anything else (one of several deleted, a placeholder moved,
copied or pasted into another shape, an undo of a deletion an earlier save
already stored) is refused rather than guessed. Plain placeholder text the store
already held stays as it is, and a text with no placeholder left deletes its values. The
merged document must mask to exactly what the save showed, or nothing is
written: a restored value can never become visible to a reader the filter masks
it for.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from kiro_crew.security import CREDENTIAL_REDACTION_TAGS

#: Every placeholder the credential pass writes. Longest first, so the encoded tag
#: is never read as a plain one.
_TAG_RE = re.compile(
    "|".join(re.escape(t) for t in sorted(CREDENTIAL_REDACTION_TAGS, key=len, reverse=True))
)

#: A JSON path: dict keys, list indexes, and ``("id", <id>)`` for a list item that
#: carries a unique string ``id`` (a canvas node or edge), so a shape keeps its
#: path when others are added, removed or restacked.
_Path = tuple[Any, ...]


_UNBACKED = (
    "this save changes hidden-text placeholders or the text between them (a copy, a move, "
    "one of several removed, or an undo of a deletion that was already saved)"
)


#: The refusal codes the route answers with, one per cause the owner can undo.
CODE_REFUSED = "masked_merge_refused"
CODE_COPIED = "masked_merge_copied"
CODE_RESTORED = "masked_merge_restored"
CODE_EDITED = "masked_merge_edited"


class MaskedMergeError(ValueError):
    """The save cannot keep the masked values without showing one or losing one.

    ``code`` names the cause when it is one the owner can undo: a hidden credential
    copied or moved to another note, one brought back after its deletion was saved,
    or an edit among several in one note.
    """

    def __init__(self, message: str, code: str = CODE_REFUSED) -> None:
        super().__init__(message)
        self.code = code


def carries_placeholder(content: str) -> bool:
    """Whether *content* holds a credential placeholder, the only case a merge acts on."""
    return bool(_TAG_RE.search(content))


def _child_keys(items: list[Any]) -> list[Any]:
    ids = [it.get("id") if isinstance(it, dict) else None for it in items]
    counts = Counter(i for i in ids if isinstance(i, str))
    keys: list[Any] = []
    for i, item_id in enumerate(ids):
        unique = isinstance(item_id, str) and counts[item_id] == 1
        keys.append(("id", item_id) if unique else i)
    return keys


def _leaves(doc: Any, path: _Path = ()) -> dict[_Path, str]:
    """Every string leaf of *doc* by path."""
    out: dict[_Path, str] = {}
    if isinstance(doc, str):
        out[path] = doc
    elif isinstance(doc, dict):
        for key, value in doc.items():
            out.update(_leaves(value, path + (key,)))
    elif isinstance(doc, list):
        for key, value in zip(_child_keys(doc), doc):
            out.update(_leaves(value, path + (key,)))
    return out


def _hidden_values(masked: str, original: str) -> list[tuple[int, str, str]] | None:
    """``(offset in masked, tag, value)`` for each placeholder in *masked*, or None.

    The masked leaf is the original with each credential value replaced by its
    tag, so the literal runs between tags pin each value. shortcut: a literal run
    that also occurs inside a value can move the split by that run, so the value's
    edges can be misattributed when the page edits text next to a placeholder;
    upgrade to the redaction plan's own spans if that shows up.
    """
    tags = list(_TAG_RE.finditer(masked))
    literals = _TAG_RE.split(masked)
    pattern = "(.*?)".join(re.escape(lit) for lit in literals)
    found = re.fullmatch(pattern, original, re.DOTALL)
    if found is None:
        return None
    return [(m.start(), m.group(), v) for m, v in zip(tags, found.groups())]


def _restore_leaf(
    masked: str, original: str, incoming: str, read_filter: Callable[[str], str]
) -> str:
    """Put *original*'s hidden values back into *incoming*, the page's edit of *masked*.

    The runs of text between *masked*'s placeholders pair them with their values;
    *incoming* must have the same number of placeholders and the same inner runs,
    so each placeholder stands where its value was. Otherwise
    :class:`MaskedMergeError`.
    """
    if incoming == masked:
        return original
    hidden = _hidden_values(masked, original)
    if hidden is None:
        raise MaskedMergeError("the stored text does not match its masked copy")
    runs, now = _TAG_RE.split(masked), _TAG_RE.split(incoming)
    if len(now) != len(runs) or now[1:-1] != runs[1:-1]:
        return _restore_beside_typed(masked, [v for _o, _t, v in hidden], incoming, read_filter)
    out = [now[0]]
    for (_offset, _tag, value), run in zip(hidden, now[1:]):
        out.extend((value, run))
    return "".join(out)


def _restore_beside_typed(
    masked: str, values: list[str], incoming: str, read_filter: Callable[[str], str]
) -> str:
    """*incoming* when the page also holds a credential it typed, kept as typed.

    A save stores what the page typed, so the stored text now masks to one
    placeholder more than the page's copy carries: the page still holds the typed
    credential itself. The page's copy, read through the filter, has the stored
    text's placeholders again, and each is a stored value where the page holds a
    placeholder or the page's own text where it holds the credential. A pairing that
    does not hold is refused. shortcut: the end of a typed credential is the first
    place the run after it occurs, so a credential containing that run can split
    early; the final mask-equality check then refuses the save.
    """
    runs, shown = _TAG_RE.split(masked), _TAG_RE.split(read_filter(incoming))
    if len(shown) != len(runs) or shown[1:-1] != runs[1:-1] or not incoming.startswith(shown[0]):
        raise MaskedMergeError(_UNBACKED, CODE_EDITED)
    out, pos = [shown[0]], len(shown[0])
    for i, (value, run) in enumerate(zip(values, shown[1:])):
        placeholder = _TAG_RE.match(incoming, pos)
        if placeholder:
            out.append(value)
            pos = placeholder.end()
        else:
            last = i == len(values) - 1
            if last and not incoming.endswith(run):
                raise MaskedMergeError(_UNBACKED, CODE_EDITED)
            end = len(incoming) - len(run) if last else incoming.find(run, pos) if run else -1
            # The typed credential must be the value already stored in its slot: a
            # reordered or newly typed one cannot be told from a value that would
            # silently take another's place.
            if end < pos or incoming[pos:end] != value:
                raise MaskedMergeError(_UNBACKED, CODE_EDITED)
            out.append(incoming[pos:end])
            pos = end
        if not incoming.startswith(run, pos):
            raise MaskedMergeError(_UNBACKED, CODE_EDITED)
        out.append(run)
        pos += len(run)
    if pos != len(incoming):
        raise MaskedMergeError(_UNBACKED, CODE_EDITED)
    return "".join(out)


def _set_leaf(doc: Any, path: _Path, value: str) -> Any:
    if not path:
        return value
    head, rest = path[0], path[1:]
    if isinstance(doc, dict):
        doc[head] = _set_leaf(doc[head], rest, value)
    else:
        keys = _child_keys(doc)
        i = keys.index(head)
        doc[i] = _set_leaf(doc[i], rest, value)
    return doc


_LONE_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _dump(doc: Any) -> str:
    # The canvas editor's own spelling (``JSON.stringify(doc, null, 1)``): other
    # characters as written, a lone surrogate escaped as it is on the wire.
    text = json.dumps(doc, indent=1, ensure_ascii=False)
    return _LONE_SURROGATE_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def _resembles_another(text: str, path: _Path, hidden: dict[_Path, tuple[str, str]]) -> bool:
    """Whether masked *text* is as close to another hidden leaf's masked form as to its own.

    Closeness is the Dice score of character pairs, linear in the text length, so a
    long note costs a request no more than reading it. A tie is refused, except against
    a leaf whose masked form is this leaf's own: two such notes cannot be told apart, so
    no value could end up under the other's words.
    """
    pairs = _pairs(text)
    own_masked = hidden[path][0]
    own = _dice(pairs, _pairs(own_masked))
    return any(
        _dice(pairs, _pairs(masked)) >= own
        for p, (masked, _value) in hidden.items()
        if p != path and masked != own_masked
    )


def _origin_unproven(text: str, path: _Path, hidden: dict[_Path, tuple[str, str]]) -> bool:
    """Whether another hidden note explains the edited masked *text* as well as its own.

    A score of closeness alone cannot prove a note's placeholder is its own:
    ``prod key <A>`` pasted over ``staging key <B>``, then `` (staging)`` typed after
    it, still scores closest to its own original. So the words before and after the
    edit's placeholders are matched against each hidden note's: a note explains them
    when they only add to or cut from that note's, and by as many characters as the
    two keep in common. The edit is refused when another note explains them at least
    as well as its own does, or strictly better when the edit keeps all of its own
    words (typing around the placeholder is the ordinary edit, and a tie cannot show
    it came from another note). A note whose masked form is this one's own is no
    rival: the two cannot be told apart, so no value could land under the other's words.
    """
    own = hidden[path][0]
    now = _TAG_RE.split(text)
    mine = _explained(own, now)
    runs = _TAG_RE.split(own)
    keeps = len(runs) == len(now) and _in_order(runs[0], now[0]) and _in_order(runs[-1], now[-1])
    return any(
        (theirs := _explained(masked, now)) is not None
        and (mine is None or theirs > mine or (theirs == mine and not keeps))
        for p, (masked, _value) in hidden.items()
        if p != path and masked != own
    )


def _explained(masked: str, now: list[str]) -> int | None:
    """Characters *masked*'s outer runs share with *now*'s, or None if they do not.

    They do when each of *now*'s outer runs only adds to or cuts from *masked*'s.
    """
    runs = _TAG_RE.split(masked)
    if len(runs) != len(now):
        return None
    total = 0
    for was, run in ((runs[0], now[0]), (runs[-1], now[-1])):
        short, long_ = sorted((was, run), key=len)
        if not _in_order(short, long_):
            return None
        total += len(short)
    return total


def _in_order(part: str, whole: str) -> bool:
    """Whether every character of *part* occurs in *whole*, in order."""
    chars = iter(whole)
    return all(c in chars for c in part)


#: How close a new note must be to a hidden one to read as a copy of it.
_COPY_SCORE = 0.6


def _new_note_cause(text: str, hidden: dict[_Path, tuple[str, str]]) -> str:
    """Why a placeholder sits in a note the stored canvas does not have.

    A note that reads like a hidden one is a copy of it; any other is one brought back
    after a saved deletion removed it (an undo).
    """
    # The placeholders are the same in every note, so only the words around them tell.
    pairs = _pairs(_TAG_RE.sub(" ", text))
    close = any(
        _dice(pairs, _pairs(_TAG_RE.sub(" ", masked))) >= _COPY_SCORE
        for masked, _value in hidden.values()
    )
    return CODE_COPIED if close else CODE_RESTORED


def _pairs(text: str) -> Counter[str]:
    return Counter(text[i : i + 2] for i in range(len(text) - 1))


def _dice(a: Counter[str], b: Counter[str]) -> float:
    total = sum(a.values()) + sum(b.values())
    return 2 * sum((a & b).values()) / total if total else 1.0


def restore_masked_values(stored: str, incoming: str, read_filter: Callable[[str], str]) -> str:
    """*incoming* with each value the masked read hid put back under its placeholder.

    *stored* is the canvas the save was based on (its ``expected_token`` names
    it), *incoming* the document the page sends, built from the masked read, and
    *read_filter* the read filter that produced that read (the caller's, never a copy).
    Returns *incoming* unchanged when it carries no placeholder.
    Raises :class:`MaskedMergeError` when the result would not mask to what the
    page showed: then a value would leak, or a placeholder is out of line with it.
    """
    if not carries_placeholder(incoming):
        return incoming
    masked = read_filter(stored)
    if not stored.strip():
        return incoming
    try:
        stored_doc = json.loads(stored)
    except ValueError as exc:
        # The masked read can parse where the stored text does not (a key block with
        # literal newlines inside a string), so the page may hold placeholders for
        # values nothing here can pair them with.
        raise MaskedMergeError(
            "the stored canvas is not a document the save can be paired with"
        ) from exc
    try:
        masked_doc, incoming_doc = json.loads(masked), json.loads(incoming)
    except ValueError as exc:
        # The filter cut the stored text into something that is not a document (an
        # unterminated key block masks to the end of the text), or the save is not
        # one: nothing pairs, and writing the page's placeholders would replace values.
        raise MaskedMergeError(
            "the masked copy of this canvas is not a document the save can be paired with"
        ) from exc
    stored_leaves, masked_leaves = _leaves(stored_doc), _leaves(masked_doc)
    if stored_leaves.keys() != masked_leaves.keys():
        raise MaskedMergeError("the masked copy does not have the stored canvas's shape")
    hidden = {p: (masked_leaves[p], v) for p, v in stored_leaves.items() if masked_leaves[p] != v}
    merged = json.loads(_dump(incoming_doc))
    restored: dict[_Path, str] = {}
    for path, text in _leaves(incoming_doc).items():
        if not carries_placeholder(text):
            continue
        if path in hidden:
            # A text that reads at least as much like another hidden text's masked
            # form as like its own was pasted or swapped in from it, edited or not:
            # placeholders carry no identity, so the value of this shape would end up
            # under the other's words. Scoring closer to its own cannot prove it is
            # not a paste, so a text another hidden note could have come from is
            # refused too. shortcut: an owner who makes a note read like another
            # masked note is refused, and pasted words edited in their middle rather
            # than at an end are caught by the score alone; upgrade with placeholder
            # identity.
            if text != hidden[path][0] and (
                _origin_unproven(read_filter(text), path, hidden)
                or _resembles_another(read_filter(text), path, hidden)
            ):
                raise MaskedMergeError(_UNBACKED, CODE_COPIED)
            restored[path] = _restore_leaf(*hidden[path], text, read_filter)
        elif path in stored_leaves:
            # Plain text the store already held, placeholder look-alike included.
            if len(_TAG_RE.findall(text)) > len(_TAG_RE.findall(stored_leaves[path])):
                raise MaskedMergeError(_UNBACKED, CODE_COPIED)
        else:
            raise MaskedMergeError(_UNBACKED, _new_note_cause(read_filter(text), hidden))
    for path, text in restored.items():
        merged = _set_leaf(merged, path, text)
    out = _dump(merged)
    if read_filter(out) != read_filter(_dump(incoming_doc)):
        raise MaskedMergeError(
            "this save would show hidden text, or no longer lines up with it; "
            "delete the hidden text whole, or reload the canvas"
        )
    return out
