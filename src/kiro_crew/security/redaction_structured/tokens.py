"""Detector B: classify whole tokens by a published format.

Each format row has literal anchors (its prefixes). One ``str.find`` loop per anchor
finds candidates; around each, the token is read by set membership and checked in
order: prefix, body alphabet and length per part, right boundary, checksum. A row
with a checksum skips both boundaries, because the checksum alone decides it. A
Secret row without one skips a body a documented example writes
(``xoxb-your-bot-token``, ``sk_live_xxxxxxxx``). Two Secret tokens written with
nothing between them, the first after a character no Secret token holds, are read
as a pair (``_glued_pair``), and so are a JWT, JWE or link token and a Secret format
token or another JOSE token glued to it: ``_glued_pair`` when the format token comes
first, ``_jose_pair`` when the JOSE token does. A Secret token written right after a
link token's signature or a paired AWS secret key is read with its left boundary
waived too (``_glued_second``).

Every detector here returns ``(hits, opens)``. ``opens`` lists the start of each unit
that the text read so far cannot decide yet (``final=False`` only): a token whose run
reaches the end of the text while it could still be a match. A stream holds output
from the earliest open unit, so streamed and whole text give the same result.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable

from .charsets import B64URL, B64URL_DOT, BOUNDARIES, cached, run_end
from .checks import CHECKSUMS, b64url_json_object, is_placeholder, is_placeholder_body
from .model import SECRET, Hit
from .table import FormatRow, JoseRow, PairRow, Part

# JOSE runs longer than every JOSE row's maximum are decided (rejected) once read.
_JOSE_TRAILING_DOTS = 3

# How many ``eyJ`` inside one first token are read as the start of a glued JOSE token:
# a JOSE read runs to the end of its run, so this bounds the work per pair.
_GLUED_JOSE_TRIES = 4


def _match_parts(text: str, pos: int, parts: tuple[Part, ...]) -> int | None:
    for part in parts:
        if part.is_literal:
            for lit in part.literals:
                if text.startswith(lit, pos):
                    pos += len(lit)
                    break
            else:
                return None
            continue
        end = run_end(text, pos, part.chars, part.max)
        length = end - pos
        if part.lengths is not None:
            if length not in part.lengths:
                return None
        elif not part.min <= length <= part.max:
            return None
        pos = end
    return pos


_HEAD = 2


def _prefix_groups(
    rows: tuple[FormatRow, ...],
) -> tuple[tuple[str, tuple[tuple[str, FormatRow], ...]], ...]:
    """Every row's prefixes grouped by their first two characters, in row order."""
    groups: dict[str, list[tuple[str, FormatRow]]] = {}
    for row in rows:
        for prefix in row.prefixes:
            groups.setdefault(prefix[:_HEAD], []).append((prefix, row))
    return tuple((head, tuple(members)) for head, members in groups.items())


def detect_formats(
    text: str,
    rows: tuple[FormatRow, ...],
    final: bool,
    origin: int,
    jose: tuple[JoseRow, ...],
) -> tuple[list[Hit], list[int]]:
    n = len(text)
    hits: list[Hit] = []
    opens: list[int] = []
    token_chars = cached(rows, _token_chars)
    # Prefix gate: one substring test per two-character head before any per-prefix search.
    for head, members in cached(rows, _prefix_groups):
        if head not in text:
            continue
        for prefix, row in members:
            # A checksum decides a token by itself, so a row with one reads the token
            # glued to a word too: whitespace a renderer strips at a message edge must
            # not hand the reader a key the redactor refuses to see.
            glued = row.checksum is not None
            i = text.find(prefix)
            while i != -1:
                bounded = glued or i == 0 or text[i - 1] not in row.left
                marks = _opening_marks(text, i) if not bounded and row.emphasis else 0
                if bounded or marks:
                    # The closing marks are part of what a stream has to wait for.
                    reach = row.max_total + marks
                    r = run_end(text, i, row.run_chars, reach + 1)
                    if not final and r == n and r - i <= reach:
                        opens.append(i)
                    else:
                        e = _match_parts(text, i + len(prefix), row.parts)
                        covered = i
                        if (
                            e is not None
                            # Opening marks count only with an equal closing run.
                            and (
                                _closes(text, e, marks)
                                if marks
                                else (glued or e == n or text[e] not in row.right)
                            )
                            and (row.checksum is None or CHECKSUMS[row.checksum](text[i:e]))
                            and not (
                                row.checksum is None
                                and row.tier == SECRET
                                and is_placeholder_body(text[i + len(prefix) : e])
                            )
                        ):
                            hits.append(Hit(i, e, row.id, row.tier, "token_format", row.certainty))
                            covered = e
                        # A pair starts only after a character no format token holds,
                        # so no pair starts inside another token, and only after the
                        # stream's look-behind, whose hits a stream drops.
                        if (
                            row.tier == SECRET
                            and i >= origin
                            and (i == 0 or text[i - 1] not in token_chars)
                        ):
                            pair = _glued_pair(text, i, prefix, row, rows, jose, final, opens)
                            if pair is not None and pair.end > covered:
                                hits.append(pair)
                i = text.find(prefix, i + 1)
    return hits, opens


#: The longest run of ``_`` marks read around a token: italics, bold, both.
_MAX_MARKS = 3


def _opening_marks(text: str, i: int) -> int:
    """How many ``_`` marks open before ``i``: 0 when the run is too long or glued to a word."""
    k = 0
    while k < min(i, _MAX_MARKS) and text[i - 1 - k] == "_":
        k += 1
    # A longer run leaves an ``_`` outside, which is a word character.
    return k if k and (k == i or text[i - 1 - k] not in BOUNDARIES["word"]) else 0


def _closes(text: str, e: int, k: int) -> bool:
    """Whether exactly ``k`` ``_`` marks stand at ``e`` with no word character after them."""
    return text.startswith("_" * k, e) and (
        e + k == len(text) or text[e + k] not in BOUNDARIES["word"]
    )


def _secret_heads(
    rows: tuple[FormatRow, ...],
) -> dict[str, tuple[tuple[str, FormatRow], ...]]:
    """Every Secret row's prefixes by their first character."""
    heads: dict[str, list[tuple[str, FormatRow]]] = {}
    for row in rows:
        if row.tier == SECRET:
            for prefix in row.prefixes:
                heads.setdefault(prefix[0], []).append((prefix, row))
    return {c: tuple(m) for c, m in heads.items()}


def _token_chars(rows: tuple[FormatRow, ...]) -> frozenset[str]:
    """Every character a Secret format reading can hold."""
    return frozenset("".join(row.run_chars for row in rows if row.tier == SECRET))


def _reads(text: str, i: int, prefix: str, row: FormatRow, e: int) -> bool:
    """Whether ``text[i:e]`` passes ``row``'s value checks (checksum or placeholder)."""
    if row.checksum is not None:
        return CHECKSUMS[row.checksum](text[i:e])
    return not is_placeholder_body(text[i + len(prefix) : e])


def _glued_pair(
    text: str,
    i: int,
    prefix: str,
    row: FormatRow,
    rows: tuple[FormatRow, ...],
    jose: tuple[JoseRow, ...],
    final: bool,
    opens: list[int],
) -> Hit | None:
    """The pair whose first token is one of ``row`` at ``i`` (``_glued``).

    The first token may end at any length its last part allows.
    """
    last = row.parts[-1]
    s = _match_parts(text, i + len(prefix), row.parts[:-1])
    if s is None:
        return None
    hi = run_end(text, s, last.chars, last.max)
    if last.lengths is not None:
        ends: Iterable[int] = [s + k for k in sorted(last.lengths) if s + k <= hi]
    else:
        ends = range(s + last.min, hi + 1)
    first = (row.id, "token_format", row.certainty)
    return _glued(
        text, i, ends, lambda e: _reads(text, i, prefix, row, e), first, rows, jose, final, opens
    )


def _glued(
    text: str,
    i: int,
    ends: Iterable[int],
    first_reads: Callable[[int], bool],
    first: tuple[str, str, str],
    rows: tuple[FormatRow, ...],
    jose: tuple[JoseRow, ...],
    final: bool,
    opens: list[int],
    run: int | None = None,
) -> Hit | None:
    """One hit from ``i`` over a first token ending at one of ``ends`` and a token glued there.

    The second token, a Secret format token (``_glued_second``) or a JOSE token, starts at
    that end with no left boundary and must end at its own right boundary (or pass its
    checksum). Each passes its own value check (``first_reads`` for the first). Neither is
    read recursively, so a pair is decided within both tokens' maximum lengths. ``first``
    (rule id, detector, certainty) names the hit when the first token is the longer, and
    always when a format token has a JOSE token glued after it, so a reader that counts
    format-token hits still counts that pair. ``run`` is where the base64url-and-dot run
    holding the ends stops, when the caller has read it. None when no token follows.
    """
    n = len(text)
    multi, link, hold, _ = cached(jose, _jose_plan)
    best = -1
    name = first
    tries = 0
    for e in ends:
        if e >= n:
            break
        if tries < _GLUED_JOSE_TRIES and text.startswith("eyJ", e):
            tries += 1
            r = run if run is not None else run_end(text, e, B64URL_DOT, hold + 1)
            if not final and r == n and r - e <= hold:
                # The second reading may still be arriving.
                opens.append(i)
            else:
                # A token glued after the second one is not read: a pair is two tokens.
                for h in _jose_hits(text, e, r, "", multi, link, (), final, opens):
                    if h.end > best and first_reads(e):
                        best = h.end
                        name = (
                            (h.rule_id, h.detector, h.certainty)
                            if first[1] == "jose" and h.end - e > e - i
                            else first
                        )
        elif not final and n - e < 3 and "eyJ".startswith(text[e:]):
            opens.append(i)
        second = _glued_second(text, e, rows, final, i, opens)
        if second is None or second[0] <= best or not first_reads(e):
            continue
        best, other = second
        name = (other.id, "token_format", other.certainty) if best - e > e - i else first
    if best < 0:
        return None
    return Hit(i, best, name[0], SECRET, name[1], name[2])


def _glued_second(
    text: str, e: int, rows: tuple[FormatRow, ...], final: bool, start: int, opens: list[int]
) -> tuple[int, FormatRow] | None:
    """``(end, row)`` of a Secret token of ``rows`` glued at ``e`` to a reading ending there.

    The token starts at ``e`` with no left boundary and must end at its own right
    boundary (or pass its checksum) and pass its own value check. ``end`` is its end,
    or ``e`` when :func:`detect_formats` reads it on its own; the furthest is kept.
    While not final, a token that may still be arriving opens ``start``.
    """
    n = len(text)
    if e >= n:
        return None
    best: tuple[int, FormatRow] | None = None
    for p, other in cached(rows, _secret_heads).get(text[e], ()):
        if not final and n - e < len(p):
            # The second reading's prefix may still be arriving.
            if p.startswith(text[e:]):
                opens.append(start)
            continue
        if not text.startswith(p, e):
            continue
        if not final and n - e <= other.max_total:
            r = run_end(text, e, other.run_chars, other.max_total + 1)
            if r == n and r - e <= other.max_total:
                opens.append(start)
                continue
        f = _match_parts(text, e + len(p), other.parts)
        if f is None:
            continue
        if other.checksum is None and f < n and text[f] in other.right:
            continue
        # A token :func:`detect_formats` reads on its own keeps its own hit.
        end = e if other.checksum is not None or text[e - 1] not in other.left else f
        if (best is None or end > best[0]) and _reads(text, e, p, other, f):
            best = (end, other)
    return best


def _glued_hit(e: int, second: tuple[int, FormatRow] | None) -> list[Hit]:
    """The hit of a second token :func:`detect_formats` does not read on its own."""
    if second is None or second[0] == e:
        return []
    end, row = second
    return [Hit(e, end, row.id, SECRET, "token_format", row.certainty)]


# ── JOSE ──


def _segments_ok(row: JoseRow, segs: list[str]) -> bool:
    if len(segs) != row.segments:
        return False
    for idx, (seg, (lo, hi)) in enumerate(zip(segs, row.segment_lengths, strict=True)):
        body = seg
        if idx in row.eyj_segments:
            if not seg.startswith("eyJ"):
                return False
            body = seg[3:]
        if not lo <= len(body) <= hi:
            return False
    return True


def _jose_ok(row: JoseRow, segs: list[str]) -> bool:
    if not _segments_ok(row, segs):
        return False
    header = b64url_json_object(segs[0])
    if header is None:
        return False
    for key in row.header_keys:
        value = header.get(key)
        if not isinstance(value, str) or not value or value.lower() == "none":
            return False
    if row.payload_object or row.payload_claims:
        payload = header if row.segments == 2 else b64url_json_object(segs[1])
        if payload is None:
            return False
        if not row.payload_claims <= payload.keys():
            return False
    return True


def _jose_plan(
    rows: tuple[JoseRow, ...],
) -> tuple[list[JoseRow], list[JoseRow], int, frozenset[str]]:
    multi = [r for r in rows if r.segments > 2]
    link = [r for r in rows if r.segments == 2]
    hold = max((r.max_total for r in rows), default=0) + _JOSE_TRAILING_DOTS
    # A character every row refuses on the left (empty when there are no rows).
    lefts = frozenset.intersection(*(r.left for r in rows)) if rows else frozenset()
    return multi, link, hold, lefts


def detect_jose(
    text: str,
    rows: tuple[JoseRow, ...],
    final: bool,
    origin: int,
    formats: tuple[FormatRow, ...],
) -> tuple[list[Hit], list[int]]:
    """JWT/JWE by full-token split; the two-segment link token by a bounded read.

    A token at or after ``origin`` with a Secret format token or another JOSE token
    glued right after it is also read as a pair (``_jose_pair``).
    """
    hits: list[Hit] = []
    opens: list[int] = []
    i = text.find("eyJ")
    if i == -1:
        return hits, opens
    n = len(text)
    multi, link, hold, lefts = cached(rows, _jose_plan)
    run_from, run_to = -1, -1
    while i != -1:
        prev = text[i - 1] if i else ""
        if prev and prev in lefts:
            i = text.find("eyJ", i + 1)
            continue
        if run_from <= i < run_to:
            r = run_to
        else:
            run_from, run_to = i, run_end(text, i, B64URL_DOT)
            r = run_to
            # Listed once per run, and only as far back as a multi row can read.
            most = cached(rows, _most_segments)
            dots = _inner_dots(text, max(i, r - hold), r, most)
        if not final and r == n and r - i <= hold:
            opens.append(i)
            i = text.find("eyJ", i + 1)
            continue
        # A token holding ``most`` dots or more before its trailing ones splits into more
        # segments than any multi row has, however many trailing dots are kept
        # (``_segments_ok``), so it is not sliced and split for them.
        some = multi if not dots or len(dots) - bisect.bisect_left(dots, i) < most else []
        found = _jose_hits(text, i, r, prev, some, link, formats, final, opens)
        hits += found
        if i >= origin:
            pair = _jose_pair(text, i, r, prev, rows, formats, final, opens)
            if pair is not None and pair.end > max((h.end for h in found), default=i):
                hits.append(pair)
        i = text.find("eyJ", i + 1)
    return hits, opens


def _most_segments(rows: tuple[JoseRow, ...]) -> int:
    """The segment count of the multi row with most segments; 0 with no multi row."""
    return max((row.segments for row in cached(rows, _jose_plan)[0]), default=0)


def _inner_dots(text: str, lo: int, r: int, most: int) -> list[int]:
    """Where the dots of ``text[lo:r]`` are, its trailing dots aside; none when under ``most``."""
    if text.count(".", lo, r) < most:
        return []
    r = lo + len(text[lo:r].rstrip("."))
    dots: list[int] = []
    p = text.find(".", lo, r)
    while p != -1:
        dots.append(p)
        p = text.find(".", p + 1, r)
    return dots


def _jose_hits(
    text: str,
    i: int,
    r: int,
    prev: str,
    multi: list[JoseRow],
    link: list[JoseRow],
    formats: tuple[FormatRow, ...],
    final: bool,
    opens: list[int],
) -> list[Hit]:
    """The JOSE readings at ``i``, whose base64url-and-dot run ends at ``r``.

    ``prev`` is the character before ``i``, which a row's left boundary may refuse;
    empty when there is none or when another token decides where this one starts.
    ``formats`` are the Secret tokens a link token may have glued after it
    (``_link_at``); with none, a link token is read only where its right boundary holds.
    """
    hits: list[Hit] = []
    for row in multi:
        if prev and prev in row.left:
            continue
        if r - i > row.max_total + _JOSE_TRAILING_DOTS:
            continue
        token = text[i:r]
        stripped = token.rstrip(".")
        dots = len(token) - len(stripped)
        if dots > _JOSE_TRAILING_DOTS:
            continue
        # Sentence dots first; then keep trailing dots as empty final segments
        # (a JWE may end in an empty tag).
        for keep in range(dots + 1):
            cand = token[: len(stripped) + keep]
            if row.allow_values and cand.rsplit(".", 1)[0] in row.allow_values:
                break
            if _jose_ok(row, cand.split(".")):
                hits.append(Hit(i, i + len(cand), row.id, row.tier, "jose", "jose"))
                break
    for row in link:
        if prev and prev in row.left:
            continue
        hits += _link_at(text, i, row, formats, final, opens)
    return hits


def _jose_pair(
    text: str,
    i: int,
    r: int,
    prev: str,
    jose: tuple[JoseRow, ...],
    formats: tuple[FormatRow, ...],
    final: bool,
    opens: list[int],
) -> Hit | None:
    """The furthest pair whose first token is a JOSE token at ``i`` (``_glued``).

    The first token's segments before its last are read whole and checked once; its
    last segment may end at any length the row allows, inside its own base64url run.
    """
    best: Hit | None = None
    for row in jose:
        if prev and prev in row.left:
            continue
        s = i
        for _lo, hi in row.segment_lengths[:-1]:
            dot = text.find(".", s, min(r, s + hi + 4))
            if dot == -1:
                break
            s = dot + 1
        else:
            lo, hi = row.segment_lengths[-1]
            stop = text.find(".", s, min(r, s + hi + 1))
            stop = min(r, s + hi + 1) if stop == -1 else stop
            if s + lo >= stop:
                continue
            if row.allow_values and text[i : s - 1] in row.allow_values:
                continue
            if not _jose_ok(row, text[i : s + lo].split(".")):
                continue
            first = (row.id, "jose", "jose")
            ends = range(s + lo, stop)
            pair = _glued(text, i, ends, _any_end, first, formats, jose, final, opens, r)
            if pair is not None and (best is None or pair.end > best.end):
                best = pair
    return best


def _any_end(_end: int) -> bool:
    """A first token checked before its ends are tried reads at every one of them."""
    return True


def _link_at(
    text: str,
    i: int,
    row: JoseRow,
    formats: tuple[FormatRow, ...],
    final: bool,
    opens: list[int],
) -> list[Hit]:
    (lo1, hi1), (lo2, hi2) = row.segment_lengths
    n = len(text)
    head_end = run_end(text, i, B64URL, hi1 + 4)
    if not lo1 + 3 <= head_end - i <= hi1 + 3:
        return []
    if head_end >= n or text[head_end] != ".":
        return []
    sig_end = run_end(text, head_end + 1, B64URL, hi2 + 1)
    second: tuple[int, FormatRow] | None = None
    if sig_end < n and text[sig_end] in row.right:
        # The signature at its longest, then a Secret token glued to it.
        sig_end = min(sig_end, head_end + 1 + hi2)
        second = _glued_second(text, sig_end, formats, final, i, opens)
        if second is None:
            return []
    if not lo2 <= sig_end - head_end - 1 <= hi2:
        return []
    if not _jose_ok(row, [text[i:head_end], text[head_end + 1 : sig_end]]):
        return []
    return [Hit(i, sig_end, row.id, row.tier, "jose", "jose"), *_glued_hit(sig_end, second)]


# ── AWS secret key by key-ID pairing ──


def _merge(windows: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for lo, hi in sorted(windows):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


class _KeyIds:
    def __init__(self, spans: list[tuple[int, int]]) -> None:
        self._spans = sorted(spans)
        self._ends = [e for _, e in self._spans]

    def near(self, start: int, end: int, window: int) -> bool:
        i = bisect.bisect_left(self._ends, start - window)
        while i < len(self._spans) and self._spans[i][0] <= end + window:
            s, e = self._spans[i]
            if e <= start or s >= end:
                return True
            i += 1
        return False


def detect_pairs(
    text: str,
    rows: tuple[PairRow, ...],
    key_id_spans: list[tuple[int, int]],
    final: bool,
    formats: tuple[FormatRow, ...],
) -> tuple[list[Hit], list[int]]:
    n = len(text)
    hits: list[Hit] = []
    opens: list[int] = []
    if final and not key_id_spans:
        return hits, opens
    for row in rows:
        ids = [(s, e) for s, e in key_id_spans if text.startswith(row.pair_prefixes, s)]
        key_ids = _KeyIds(ids)
        reach = row.window + row.length + 1
        windows = [(max(0, s - reach), min(n, e + reach)) for s, e in ids]
        # A key ID still to come could pair with a candidate near the end.
        id_len = 21  # key ID (20) plus the boundary character after it
        if not final:
            windows.append((max(0, n - (row.window + row.length + id_len + 2)), n))
        for lo, hi in _merge(windows):
            pos = lo
            while pos < hi:
                if text[pos] not in row.left:
                    pos += 1
                    continue
                a = pos
                while a > 0 and text[a - 1] in row.left and pos - a <= row.length:
                    a -= 1
                if a > 0 and text[a - 1] in row.left:
                    pos = run_end(text, pos, row.chars)
                    continue
                b = run_end(text, pos, row.chars, row.length + 1 - (pos - a))
                second: tuple[int, FormatRow] | None = None
                if b - a > row.length:
                    pos = run_end(text, b, row.chars)
                    # The value may end where a Secret token glued to it starts.
                    b = a + row.length
                    second = _glued_second(text, b, formats, final, a, opens)
                    if second is None:
                        continue
                else:
                    pos = b
                if b == n and not final:
                    opens.append(a)
                    continue
                if b - a != row.length:
                    continue
                if second is None and b < n and text[b] in row.right:
                    continue
                value = text[a:b]
                if row.allow_suffixes and value.endswith(row.allow_suffixes):
                    continue
                if is_placeholder(value):
                    continue
                if key_ids.near(a, b, row.window):
                    hits.append(Hit(a, b, row.id, row.tier, "key_id_pair", "key_id_pair"))
                    hits += _glued_hit(b, second)
                elif not final and n < b + row.window + id_len:
                    opens.append(a)
    return hits, opens
