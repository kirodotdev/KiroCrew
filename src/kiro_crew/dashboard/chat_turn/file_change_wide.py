"""UTF-16 and UTF-32 text on a file-change entry, read as the text it holds.

A stored side is the gated read's UTF-8 text. Read that way, the characters of
UTF-16 or UTF-32 text sit between NULs or are replaced, the credential pass
matches nothing, and the side would show a credential the pass masks in the
same text saved as UTF-8. So a read keeps its bytes when they may be wide
text (``_kept_read_bytes``), and after the turn budget ``_read_wide_sides``
reads each kept entry's sides from them:

* An entry none of whose wide readings the pass changes is stored as read.
* Else each wide side is stored as the file's own reading, through the pass,
  when what is stored gives nothing back (``_wide_left_readable``).
* Else the entry keeps its path and loses its content (``_WIDE_TEXT_OMITTED``).
  So does an entry that holds windows of a large file when the whole sides
  behind them, as far as the turn still holds them, hold something the pass
  changes: a window can start inside a credential the pass sees only whole.

A side with no bytes is read from its own text. That text is not the file's
bytes:
where the read replaced a character, something the pass would mask can stay as
read, and a side masked there can show some characters wrongly. A side with no
wide run of its own is read the way the other side is only when its bytes are
the other side's first bytes.

The readings run after the budget, so order and demotion are decided on the
text as read; a reading changes flags only on an entry it cuts shorter or
leaves without content. Each result is handed to the flush as it is ready: a
wait that ends first attaches the entries read so far and the rest as read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.security import redact

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _MAX_TURN_FULL_CONTENT_CHARS
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _MAX_SNAPSHOT,
        _SNAPSHOT_TRUNCATION_MARKER,
        _cap_redacted,
        _lf_newlines,
        _safe_read_file_text,
        _Snapshot,
        _truncate_snapshot,
    )

#: ``omitted_reason`` of an entry whose wide text holds something the pass masks
#: and whose sides could not be stored without it.
_WIDE_TEXT_OMITTED = "wide_text"

#: One reading of a side: codec, the byte it starts at, its text, its text through the pass.
_WideReading = tuple[str, int, str, str]


def _reads_as_utf8(raw: bytes) -> bool:
    """Whether *raw* is UTF-8 text, a last character the read's cap cut short aside."""
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as error:
        return error.end == len(raw) and error.reason == "unexpected end of data"
    return True


def _kept_read_bytes(raw: bytes, text: str) -> bytes | None:
    """*raw*, the bytes a read returned, when they may be wide text; else None.

    *text* is *raw* decoded as UTF-8 with replacement. Wide text has a NUL in
    every ASCII character. Wide text with no ASCII in it may hold no NUL, and
    its bytes may or may not read as UTF-8. So the bytes are kept when they hold
    a NUL or do not read as UTF-8 (a replacement character the file itself holds
    is UTF-8); wide text with no NUL that reads as UTF-8 keeps none. They are the
    read's own, at most ``_MAX_RECONSTRUCT_BYTES``; the off-loop flush bounds a
    turn's totals with ``_bound_kept_bytes`` and ``_hold_after_bytes``.
    """
    if b"\x00" in raw or ("\ufffd" in text and not _reads_as_utf8(raw)):
        return raw
    return None


def _bound_kept_bytes(changes: list[dict[str, Any]]) -> None:
    """Hold the turn's kept before-bytes to ``_MAX_TURN_FULL_CONTENT_CHARS``, newest first.

    Counted apart from the whole texts the same bound holds, so the bytes never
    push a whole text out.
    """
    total = 0
    for held in reversed(changes):
        raw = held.get("content_raw")
        if raw is None:
            continue
        total += len(raw)
        if total > _MAX_TURN_FULL_CONTENT_CHARS:
            total -= len(held.pop("content_raw"))


def _hold_after_bytes(
    reads: dict[str, tuple[_Snapshot | None, tuple[str, str] | None]],
    held: list[tuple[str, int]],
    key: str,
) -> None:
    """Count the bytes *key*'s read kept; past the turn's bound the oldest reads drop theirs.

    *held* lists ``(key, size)`` for each read that still carries bytes, oldest
    first, so a turn's reads hold at most the bound and one read's bytes at a time.
    """
    after = reads[key][0]
    if after is None or after.raw is None:
        return
    held.append((key, len(after.raw)))
    while len(held) > 1 and sum(size for _key, size in held) > _MAX_TURN_FULL_CONTENT_CHARS:
        oldest, _size = held.pop(0)
        snapshot, whole = reads[oldest]
        if snapshot is not None:
            reads[oldest] = (snapshot._replace(raw=None), whole)


def _held_whole_before(fc: dict[str, Any]) -> str | None:
    """The whole before the turn holds for *fc*: the proven one, else a pending edit's candidate."""
    pending = fc.get("pending_str_replace")
    candidate = pending.get("whole_candidate") if isinstance(pending, dict) else None
    return fc.get("full_content") or (candidate[0] if candidate else None)


def _wide_reading(raw: bytes, codec: str, start: int) -> str:
    """*raw* read in *codec* from byte *start*, folded and cut the way a UTF-8 side is."""
    return _truncate_snapshot(_lf_newlines(raw[start:].decode(codec, errors="replace"))).content


def _wide_side_readings(text: str, raw: bytes | None) -> tuple[bytes, list[_WideReading]]:
    """One stored side's bytes and each wide reading of them.

    The bytes are the read's own when it kept them, so a reading is cut at the
    character count any side is cut at. Else they are the side's text written
    back as UTF-8 with the cut's marker set aside; a side with no NUL in it has
    no wide text to read.
    """
    from kiro_crew.dashboard.file_diff import wide_text

    if raw is None:
        if "\x00" not in text:
            return b"", []
        raw = text.removesuffix(_SNAPSHOT_TRUNCATION_MARKER).encode("utf-8", "surrogatepass")
    found = []
    for codec, _width, start in wide_text.alignments(raw):
        reading = _wide_reading(raw, codec, start)
        found.append((codec, start, reading, redact(reading)))
    return raw, found


def _own_reading(
    raw: bytes, found: list[_WideReading], ways: list[tuple[int, str]]
) -> tuple[str, str]:
    """``(codec, text through the pass)`` of the reading of *raw* that is the file's own text.

    *ways* are the ``(start, codec)`` readings found on either side of the
    entry: the two sides are one file, so a side with no run of plain characters
    to find it by is read the way the other is. A wide file starts on a code
    unit, so the reading from its first byte comes first; the other byte order
    read one byte on gives the same ASCII and is not the file's text. Then the
    reading with the fewest replacement, NUL and non-characters, then the one
    with the most ASCII, which the other byte order from the same byte has none of.
    """
    done = {(start, codec): (reading, redacted) for codec, start, reading, redacted in found}

    def rank(way: tuple[int, str]) -> tuple[int, int, int]:
        reading = done[way][0] if way in done else _wide_reading(raw, way[1], way[0])
        bad = sum(reading.count(char) for char in ("\ufffd", "\x00", "\ufffe", "\uffff"))
        return (way[0], bad, -len(reading.encode("ascii", errors="ignore")))

    start, codec = min(ways, key=rank)
    if (start, codec) in done:
        return codec, done[(start, codec)][1]
    return codec, redact(_wide_reading(raw, codec, start))


def _wide_left_readable(stored: str, codec: str) -> bool:
    """Whether *stored*, a reading in *codec* through the pass, still gives back what the pass masks.

    Written back in the codec it was read in, the text is the side's bytes
    again, less what was masked. A credential at another byte offset or in
    another encoding reads as other characters in the stored text and would be
    recovered from them, so every wide reading of those bytes and their UTF-8
    reading must be text the pass leaves alone. So must every wide reading of
    the stored text's own UTF-8 bytes, which is what the Files tab checks.
    """
    from kiro_crew.dashboard.file_diff import wide_text

    body = stored.removesuffix(_SNAPSHOT_TRUNCATION_MARKER)
    back = body.encode(codec, "surrogatepass")
    as_utf8 = back.decode("utf-8", errors="replace")
    if redact(as_utf8) != as_utf8:
        return True
    return any(
        redact(reading) != reading
        for data in (back, body.encode("utf-8", "surrogatepass"))
        for reading in wide_text.readings(data)
    )


def _windows_hold_masked(
    entry: dict[str, Any],
    before_raw: bytes | None,
    after_raw: bytes | None,
    before_whole: str | None,
    after_stamp: tuple[int, ...] | None,
) -> bool:
    """Whether the whole sides behind *entry*'s windows hold wide text the pass changes.

    Each whole side is the read's bytes, else the whole before's text, else the
    windows themselves. Read whole, never cut: the windows may lie anywhere in it.
    An after whose read lost its bytes to the turn's bound is read again, and
    that read counts only while the file is the revision the windows were cut
    from (*after_stamp*, the first read's ``_read_stamp``). A side checked from
    text or from its windows is not the file's bytes, and the check can miss there.
    """
    from kiro_crew.dashboard.file_diff import wide_text

    after = entry["after"]
    sides = [(before_raw, before_whole or entry["before"]), (after_raw, after)]
    if after_raw is None and after_stamp is not None and ("\x00" in after or "\ufffd" in after):
        again = _safe_read_file_text(entry["path"], whole=True)
        if again is not None and again.stamp == after_stamp:
            sides.append((again.raw, ""))
    for raw, text in sides:
        if raw is None:
            raw = text.encode("utf-8", "surrogatepass") if "\x00" in text else b""
        for reading in wide_text.readings(raw):
            reading = _lf_newlines(reading)
            if redact(reading) != reading:
                return True
    return False


def _read_wide_entry(
    entry: dict[str, Any],
    before_raw: bytes | None,
    after_raw: bytes | None,
    before_whole: str | None = None,
    after_stamp: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """*entry* as it is stored: itself, or a copy with its wide sides read or its content gone.

    *entry* is never written to. It is returned as it is when it stores no text
    (two whole sides proven equal store none) and when the pass changes no wide
    reading of its sides. *before_whole* is the whole before a windowed entry
    was cut from, when the turn held it, and *after_stamp* names the revision
    its after was read from.
    """
    if not (entry.get("before") or entry.get("after")):
        return entry
    stored: dict[str, Any] | None = {}
    if entry.get("excerpt"):
        if not _windows_hold_masked(entry, before_raw, after_raw, before_whole, after_stamp):
            return entry
        stored = None
    sides = {
        name: (
            _wide_side_readings(entry[name], raw)
            if stored is not None and entry[name]
            else (b"", [])
        )
        for name, raw in (("before", before_raw), ("after", after_raw))
    }
    if stored is not None and not any(
        f[3] != f[2] for _raw, found in sides.values() for f in found
    ):
        return entry
    ways = sorted({(f[1], f[0]) for _raw, found in sides.values() for f in found})
    for name, (raw, found) in sides.items():
        if stored is None:
            break
        as_read = entry.get(name) or ""
        if not (found or (raw and as_read.count("\x00") * 4 >= len(as_read))):
            # No run of plain characters to find wide text by: UTF-8, Latin-1 or
            # binary, which stay as read, or wide text with no ASCII in it. When the
            # bytes are the other side's first bytes, this is that file's own text.
            own = raw or as_read.removesuffix(_SNAPSHOT_TRUNCATION_MARKER).encode(
                "utf-8", "replace"
            )
            other, other_found = sides["after" if name == "before" else "before"]
            if not (own and other_found and len(own) % 2 == 0 and other.startswith(own)):
                continue
            raw = own
        codec, text = _own_reading(raw, found, ways)
        text, _cut = _cap_redacted(text, _MAX_SNAPSHOT, _SNAPSHOT_TRUNCATION_MARKER)
        if as_read.endswith(_SNAPSHOT_TRUNCATION_MARKER) and not text.endswith(
            _SNAPSHOT_TRUNCATION_MARKER
        ):
            text += _SNAPSHOT_TRUNCATION_MARKER  # the entry is flagged as cut: keep its marker
        if len(text) > len(as_read):
            # The budget was spent on the side as read: the stored side is never longer.
            keep = max(0, len(as_read) - len(_SNAPSHOT_TRUNCATION_MARKER))
            text = text[:keep] + _SNAPSHOT_TRUNCATION_MARKER
            stored.update(truncated=True, snapshot_limit_chars=_MAX_SNAPSHOT)
        if _wide_left_readable(text, codec):
            stored = None
        else:
            stored[name] = text
    if stored is not None:
        return {**entry, **stored}
    kept = {k: v for k, v in entry.items() if k not in ("snapshot_limit_chars", "excerpt")}
    return {
        **kept,
        "before": "",
        "after": "",
        "truncated": True,
        "content_omitted": True,
        "omitted_reason": _WIDE_TEXT_OMITTED,
    }


def _read_wide_sides(
    result: tuple[dict[str, Any], int, int],
    raws: dict[int, tuple[Any, ...]],
    handover: dict[str, Any] | None,
) -> tuple[dict[str, Any], int, int]:
    """*result*, the flush's finished ``(meta, demoted, dropped)``, with its wide sides read.

    *raws* holds, by ``id``, each entry's kept before and after bytes, the
    whole before the turn held for it and the stamp of its after read.
    *handover* is how a flush that may stop waiting takes what is ready:
    ``handover["ready"]`` is *result* before any side is read, then the result
    after each entry that changed, each in objects nothing writes to afterwards
    (a changed entry is a new dict in a new list). Once the flush sets
    ``handover["abandoned"]`` no further entry is started.
    """
    file_meta, demoted, dropped = result
    if handover is not None:
        handover["ready"] = result
    entries: list[dict[str, Any]] = file_meta["file_changes"]
    for index, entry in enumerate(entries):
        if handover is not None and handover.get("abandoned"):
            break
        if entry.get("content_omitted"):
            continue
        read = _read_wide_entry(entry, *raws.get(id(entry), (None, None, None, None)))
        if read is entry:
            continue
        entries = [*entries[:index], read, *entries[index + 1 :]]
        file_meta = {**file_meta, "file_changes": entries}
        result = (file_meta, demoted, dropped)
        if handover is not None:
            handover["ready"] = result
    return result
