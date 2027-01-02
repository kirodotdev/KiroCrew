"""Cuts of text a decision request sends, placed by the gate's own credential detector.

The gate scans a request as it is sent, and part of a credential matches nothing there:
the end is cut off, or the text that names it (a label, a paired key ID) is. So a cut
keeps no part of anything the detector finds in the uncut text unless the whole of it
is kept and the detector still finds it in the kept text, where the gate refuses it.

The spans are those of :func:`~kiro_crew.security.redaction._credential_redaction_plan`,
the plan the gate's scan (``decisions.gate.scrub_reason``) reads. Both read a text as
written only (``redaction_structured.readings.escapes_as_written``), so a key found here
in a request's JSON form is one the gate reads there. The gate also reads
vendor spellings that plan leaves (a scoped ``sk-ant-`` key whose body that row's own
shape declines), so no cut falls inside a run of printable ASCII without a space, which
every such key is.

The owner can turn the credential pass off for what they read (``redaction_switch``). The
gate reads in full all the same, since the decision model is not the owner, and so do these
cuts (``always_scan``): placed by an empty plan, one could leave a key's value without the
name the gate knows it by.
"""

from __future__ import annotations

import json
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from itertools import accumulate
from typing import Any

#: Ends a cut head, so a reader sees that text was left out.
MARK = "\u2026"
#: Rescans one cut makes before it drops everything from the first credential on.
MAX_LAPS = 8
#: Letters and digits in one run, with both in it, that a generated value holds and
#: ordinary words after "Password:" do not (:func:`_line_start_keys`).
_GENERATED_RUN = 8
#: Characters past a cut that decide it for ordinary text (:func:`_settled`): room for the
#: end of a word, so that the detector holds nothing back before the cut.
NEAR = 64


def well_formed(text: str) -> str:
    """*text* with no half of a surrogate pair in it, which no request body can hold: two
    halves side by side are the character they spell, and one alone is U+FFFD. A page's
    text can hold one, and a cut counted in UTF-16 units leaves one."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return text


def rejoined(head: str, after: str) -> tuple[str, int]:
    """*head* and the text *after* it as one :func:`well_formed` text, and where *head*
    ends in it. A pair the page's cap parted belongs to *after*."""
    if "\ud800" <= head[-1:] <= "\udbff":
        head, after = head[:-1], head[-1] + after
    head = well_formed(head)
    return head + well_formed(after), len(head)


def cut_head(text: str, limit: int) -> str:
    """The start of *text* in at most *limit* characters, :data:`MARK` included; *text*
    itself when it fits."""
    if len(text) <= limit:
        return text
    return _head(text, limit - 1)[0] if limit > 0 else ""


def cut_head_noting(text: str, limit: int) -> tuple[str, bool]:
    """:func:`cut_head`, and whether it left out a credential that starts before the cut:
    what a caller asks who acts on a credential in the text, since the scan finds nothing
    in the kept part. One the detector has not decided by the end of what is read counts:
    taken for lost it costs that caller a turn, missed it costs the news. A cut inside any
    other long run is not one, nor is a credential that starts past the cut."""
    if len(text) <= limit or limit <= 0:
        return cut_head(text, limit), False
    end = limit - 1
    kept, starts = _head(text, end, noting=True)
    starts += [start for start, _end in _vendor_keys(text)]
    return kept, any(len(kept) - len(MARK) <= start < end for start in starts)


def holds_credential(text: str) -> bool:
    """Whether the gate's scan finds a credential in *text*."""
    return bool(_found(text))


def without_credentials(text: str) -> str:
    """*text* with :data:`MARK` for each credential the gate's scan finds in it: for text
    whose characters are changed before the gate reads it, so the scan could miss one."""
    return _without(text, _found)[0]


def without_folded_keys(text: str) -> str:
    """*text*, whose runs of white space a page folded to one space each, with
    :data:`MARK` for each key that is read only at the start of a line (a line of a diff,
    an entry of a YAML file). A key the scan finds in the text as it is stays, and the
    gate refuses the request."""
    return _without(text, _folded_keys)[0]


def _folded_keys(folded: str) -> list[tuple[int, int]]:
    found = _line_start_keys(folded)
    read = _found(folded) if found else []
    return [(start, end) for start, end in found if not _within(start, end, read)]


def without_unread_keys(text: str, quoted: bool = False) -> str:
    """*text* for a field of a decision request, with :data:`MARK` for each key the gate
    would not read there. A key it reads stays, and the gate refuses the request.

    A request is JSON: a quote stands before the text and its line breaks are escaped,
    so a key read only after a command word or at the start of a line is not read. With
    *quoted*, the text can also be put after other words, its white space folded, with
    quotes around it or none (``button "..."``), as the browser's requests put a name."""

    def unread(text: str) -> list[tuple[int, int]]:
        keys = _found(text)
        if not keys:
            return []
        forms = [text]
        if quoted:
            forms += [
                form for t in (text, " ".join(text.split())) for form in (f'a "{t}"', f"a {t}")
            ]
        read = []
        for form in forms:
            sent = _as_field(form)
            read.append([sent[start:end] for start, end in _found(sent)])
        lost = []
        for start, end in keys:
            value = text[start:end]
            spellings = {value, " ".join(value.split())}
            spellings |= {json.dumps(v, ensure_ascii=False)[1:-1] for v in spellings}
            if not all(any(v in part for v in spellings for part in parts) for parts in read):
                lost.append((start, end))
        return lost

    return _without(text, unread)[0]


def _as_field(text: str) -> str:
    """*text* as a request's JSON body holds it, which is what the gate scans."""
    return json.dumps({"text": text}, ensure_ascii=False)


def state_without_unread_keys(state: dict[str, Any]) -> dict[str, Any]:
    """*state* with :func:`without_unread_keys` of every string in it. A name in a mapping
    is a string of the request as well (the agent names its own ``read`` answers): one that
    holds such a key is ``name_<i>`` there, a name no other entry has."""
    texts: dict[str, None] = {}

    def note(text: str) -> str:
        texts[text] = None
        return text

    each_string(state, note)
    held = texts_with_keys(list(texts))
    if not held:
        return state
    return dict(each_string(state, lambda t: without_unread_keys(t) if t in held else t))


def each_string(value: Any, turn: Callable[[str], str]) -> Any:
    """*value* with *turn* of each string in it. A name *turn* changes gets an alias."""
    if isinstance(value, str):
        return turn(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if isinstance(k, str) and turn(k) != k:
                free = (f"name_{j}" for j in range(i, i + 2 * len(value) + 1))
                k = next(name for name in free if name not in value and name not in out)
            out[k] = each_string(v, turn)
        return out
    return [each_string(v, turn) for v in value] if isinstance(value, (list, tuple)) else value


def texts_with_keys(texts: list[str], folded: bool = False) -> set[str]:
    """Those of *texts* that can hold a key, from one scan of all of them, each on lines of
    its own. With *folded*, a key only :func:`without_folded_keys` reads counts too."""
    whole = "\n\n".join(texts)
    spans = _found(whole) + (_line_start_keys(whole) if folded else [])
    starts = [0, *accumulate(len(text) + 2 for text in texts)]
    held: set[str] = set()
    for start, end in spans:
        first = bisect_right(starts, start) - 1
        held.update(texts[first : bisect_left(starts, end)])
    return held


def _without(
    text: str, find: Callable[[str], list[tuple[int, int]]], edge: int = 0
) -> tuple[str, int]:
    """*text* with :data:`MARK` for each span *find* gives, read again until none is left;
    and where the character at *edge* stands in it, or the mark of a span across it."""
    for _ in range(MAX_LAPS):
        spans: list[tuple[int, int]] = []
        for start, end in find(text):
            if text[start:end] == MARK:
                continue  # A URL parameter's value is read whatever it is, the marker included.
            if spans and start < spans[-1][1]:
                spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
            else:
                spans.append((start, end))
        if not spans:
            return text, edge
        kept, at, moved = [], 0, edge
        for start, end in spans:
            kept.append(text[at:start])
            at = end
            if end <= edge:
                moved += len(MARK) - (end - start)
            elif start < edge:
                moved += start - edge
        text, edge = MARK.join([*kept, text[at:]]), moved
    return MARK, 0


def hides(text: str, shown: str) -> bool:
    """Whether *shown*, what a request holds of *text* (its characters changed, or other
    words put around it), hides from the scan a credential that *text* holds."""
    values = [text[start:end] for start, end in _found(text)]
    read = [shown[start:end] for start, end in _found(shown)] if values else []
    return any(not any(value in part for part in read) for value in values)


def cut_field(head: str, after: str, folded: bool = False) -> str:
    """*head* of a page text cut to its cap, with :data:`MARK`; *after* is the text that
    follows it on the page, read here and never sent (``snapshot_walker.js`` ``cut``).
    With *folded*, :func:`without_folded_keys` reads the two before the cut, which stays
    where *head* ends: a key replaced in *head* brings no text of *after* before it."""
    text, end = rejoined(head, after)
    if folded:
        text, end = _without(text, _folded_keys, end)
    return _head(text, end)[0]


def settled_cut(head: str, after: str) -> str | None:
    """:func:`cut_field` of a folded *head* whose cut needs no look at the rest of *after*,
    and in which no request hides a key, since none starts there; else ``None``."""
    text, end = rejoined(head, after)
    end = _run_start(text, end)
    return text[:end] + MARK if _settled(text, end, folded=True) else None


def cut_tail(text: str, limit: int) -> str:
    """The end of *text* in at most *limit* characters; *text* itself when it fits.

    The whole text is read, since what names a credential can stand any distance before
    its end (a private-key block's first line). Callers pass text of a bounded length."""
    if len(text) <= limit:
        return text
    start = len(text) - max(0, limit)
    spans = _spans(text)
    for _ in range(MAX_LAPS):
        start = _run_end(text, start)
        after = [(s, e) for s, e in spans if e > start]
        found = [(s + start, e + start) for s, e in _spans(text[start:])] if after else []
        lost = [e for s, e in after if s < start or not _within(s, e, found)]
        if not lost:
            return text[start:]
        start = max(lost)
    return text[_run_end(text, max(start, spans[-1][1])) :]


def _head(text: str, end: int, noting: bool = False) -> tuple[str, list[int]]:
    """``text[:end]``, ended earlier where a credential needs it, with :data:`MARK`; and,
    with *noting*, where each credential starts that the detector found, or had not
    decided, before *end*.

    Without *noting* it is enough that none starts before the run *end* falls in, since
    that run is left out whole. Which text to keep does not depend on *noting*.

    The scan reads ``stream.CONTEXT`` characters past *end*: what the detector's own
    stream keeps to read a value with its label or its paired key ID. A unit the detector
    has not decided by there (one longer than that) is dropped from its start."""
    from kiro_crew.security.redaction_structured import compat
    from kiro_crew.security.redaction_structured.readings import escapes_as_written
    from kiro_crew.security.redaction_structured.stream import CONTEXT

    if _settled(text, end if noting else _run_start(text, end)):
        return text[: _run_start(text, end)] + MARK, []
    window = text[: end + CONTEXT]
    spans = _spans(window)
    with escapes_as_written():
        held = compat.stream_read("", window)
    starts = [start for start, _end in spans]
    if held is None:
        return MARK, [0]
    if held.undecided or held.tail:
        end = min(end, held.cut)
        if len(window) < len(text):  # Else the text ends there, and *spans* are all it holds.
            starts.append(held.cut)
    for _ in range(MAX_LAPS):
        end = _run_start(text, end)
        before = [(s, e) for s, e in spans if s < end]
        found = _spans(text[:end] + MARK) if before else []
        lost = [s for s, e in before if e > end or not _within(s, e, found)]
        if not lost:
            return text[:end] + MARK, starts
        end = min(lost)
    return text[: _run_start(text, min(end, spans[0][0]))] + MARK, starts


def _settled(text: str, end: int, folded: bool = False) -> bool:
    """Whether no credential starts before a cut of *text* at *end*, whatever follows.

    A credential that starts before the cut can be read only with text far past it. The
    detector's own stream says so from the start of the text alone: it holds back from
    where a later character could still change what it reads. So where it finds nothing and
    holds nothing before the cut in *text* up to :data:`NEAR` characters past it, no more
    of the text is read. With *folded*, each reading of :func:`_line_start_keys` too."""
    from kiro_crew.security.redaction_structured import compat
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    near = text[: end + NEAR]
    for reading in (near, *(_line_readings(near) if folded else ())):
        # The detector also reads compatibility forms (full-width letters) as plain ones.
        plain = unicodedata.normalize("NFKC", reading)
        cut = len(unicodedata.normalize("NFKC", reading[:end]))
        forms = [(reading, end)] if plain == reading else [(reading, end), (plain, cut)]
        for form, at in forms:
            with escapes_as_written():
                held = compat.stream_read("", form, boundary=True)
            if held is None or held.secrets or held.tail or held.cut < at:
                return False
    return True


def _spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each credential value the detector finds, in text order."""
    from kiro_crew.security.redaction import _credential_redaction_plan
    from kiro_crew.security.redaction_structured.readings import escapes_as_written
    from kiro_crew.security.redaction_switch import always_scan

    with always_scan(), escapes_as_written():
        return [(start, end) for start, end, _tag in _credential_redaction_plan(text)[0]]


def _vendor_keys(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each key only the gate's own spellings name, to the end of its run."""
    from kiro_crew.decisions.gate import _CREDENTIAL_RE

    return [(m.start(), _run_end(text, m.end())) for m in _CREDENTIAL_RE.finditer(text)]


def _found(text: str) -> list[tuple[int, int]]:
    """Every credential the gate's scan finds in *text*, in text order."""
    return sorted(_spans(text) + _vendor_keys(text))


def _line_start_keys(text: str) -> list[tuple[int, int]]:
    """Every credential found in *text* when a space in it is read as a line break: the
    offsets are the same, one character for one.

    Read twice. With every space a break, a key stands at the start of its line. With a
    break only before a word that ends in ``:``, a label also keeps its value beside it
    (``host: db password: ...``); "Sign in Password: see-the-handbook" reads the same, so
    that reading takes only a value with a run no ordinary word holds."""
    from kiro_crew.security.redaction_structured.model import PLAN_TAGS

    broken, entries = _line_readings(text)
    found = _found(broken)
    found += [(start, end) for start, end in _found(entries) if _generated(text[start:end])]
    return sorted(span for span in set(found) if not text.startswith(PLAN_TAGS, span[0]))


def _line_readings(text: str) -> tuple[str, str]:
    words = text.split(" ")
    # A line break can stand in a word; only what is before it follows the space.
    entries = "".join(
        ("\n" if word.split("\n", 1)[0].endswith(":") else " ") + word for word in words
    )[1:]
    return text.replace(" ", "\n"), entries


def _generated(value: str) -> bool:
    runs = "".join(ch if ch.isascii() and ch.isalnum() else " " for ch in value).split()
    return any(len(r) >= _GENERATED_RUN and not r.isalpha() and not r.isdigit() for r in runs)


def _within(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= start and end <= e for s, e in spans)


def _inside_run(text: str, at: int) -> bool:
    """Whether *at* falls between two printable ASCII characters other than the space."""
    return 0 < at < len(text) and "!" <= text[at - 1] <= "~" and "!" <= text[at] <= "~"


def _run_start(text: str, at: int) -> int:
    while _inside_run(text, at):
        at -= 1
    return at


def _run_end(text: str, at: int) -> int:
    while _inside_run(text, at):
        at += 1
    return at
