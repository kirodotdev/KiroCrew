"""A tool call's own fields, redacted, for the machine owner's Crew API.

The chat's rows and frames show a call as one text: its input as JSON, or an edit as a
unified diff. This module turns the fields the engine sent
(``kiro_crew.acp.tool_call_facts``) into the plain JSON that ``crew`` of an
``mcp_call`` item shows: ``kind``, ``status``, ``input``, ``diffs``, ``locations`` and
what is known of the output's size. The live stream (``crew_api_chat_stream``) holds all of
them, in memory. The chat's saved row (``meta`` under :data:`META_KEY`) keeps only
:data:`SAVED`: a chat's file is rotated by its size and its archives expire, so a second
copy of an input or an edit there would cost the chat its oldest rows sooner.

Every text goes through :func:`scan`, ``security.redact`` in full whatever the owner's
redaction setting says, in two ways. The whole value goes through it as one JSON text,
the form the string ``arguments`` is redacted in, and each string of it on its own, keys
and paths too. A string is shown only when it is also left standing in the whole text, so
a secret split over several values, such as a private key sent line by line, is shown no
more than the text form shows it. :data:`DROPPED` stands in place of a value that is not.
Nothing the redactor could not settle is sent.

Limits. A value is counted, weighed and scanned whole (:func:`_shown`) before any part of
it is left out for its size, so no part is shown that the scan of all of it would hide.
One whose JSON is over ``chat_utils._MAX_TOOL_FIELD`` bytes, the bound the string form
has, that holds more than :data:`MAX_VALUES` keys and values, or that is deeper than
:data:`MAX_DEPTH`, is not scanned and none of its texts is shown: an input and the
locations are ``None``, edits keep only their paths (:func:`_edits`), and an approval's
options only the kinds of the two that answer it (:func:`shown_options`). What was scanned
is then cut: the edits of one call share :func:`max_edit_bytes`, and an edit past it keeps
its path, with ``new_text`` and ``old_text`` ``None``. Locations past the same bound, and
edits or locations past :data:`MAX_ENTRIES`, are left out.

Each long field has a flag that says so (:data:`FLAGS`): true when any of what the engine
gave is left out, false when nothing is, so a null beside a false one was never given.
"""

from __future__ import annotations

import json
import math
import re
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from kiro_crew.agent_sdk.drivers.acp_vocab import ACP_TOOL_STATUSES, ToolCallFacts
from kiro_crew.security.redaction import REDACTION_UNAVAILABLE_TAG

#: The key of a tool row's ``meta`` that holds the value. Only the owner's items route
#: reads it: every path that sends a row's ``meta`` to a client or an app takes it out
#: first (:func:`without_tool_data`, :func:`rows_without_tool_data`,
#: :func:`line_without_tool_data`).
META_KEY: Final = "crew_tool"
#: What stands in place of a value the redactor could not settle.
DROPPED: Final = REDACTION_UNAVAILABLE_TAG
#: The deepest value shown. It bounds the passes :func:`_settle` makes over one value.
MAX_DEPTH: Final = 32
#: The most keys and values one value holds: each one is a scan of its own.
MAX_VALUES: Final = 10_000
#: The most values that may be missing from the redacted whole before the value is given
#: up: each one is a search through all of it.
MAX_MISSING: Final = 256
#: The most edits, and the most locations, one call keeps: the parts one turn's record
#: keeps (``crew_api_chat_stream.MAX_PARTS``).
MAX_ENTRIES: Final = 1024
#: How much text is scanned to find the smallest part to drop (:func:`_settle`): this many
#: times the value's own, and for a small value this many characters. It protects the turn,
#: which waits for the scan.
SETTLE_TIMES: Final = 4
SETTLE_CHARS: Final = 262_144
#: The longest path kept, as the parsers bound one
#: (``tool_call_provenance.TOOL_CALL_CACHE_MAX_PATH_CHARS``).
MAX_PATH_CHARS: Final = 4096
#: The longest kind or stop reason shown, as a row's own ``kind`` is bounded. A longer one
#: is cut and ends in :data:`CUT`.
MAX_WORD_CHARS: Final = 64
CUT: Final = "\u2026"
#: The most bytes of JSON one approval's options take. It protects the gateway's memory:
#: what one waiting approval holds, and what the stream's record holds of it. The longest
#: list the recorded frames of the engines hold (``test/fixtures/acp_frames``) takes 326
#: bytes. 136 lists were measured, of every engine with recordings: antigravity, claude,
#: codex, copilot, deepseek, goose, kas, kiro, mimocode, opencode, pi and strands.
MAX_OPTIONS_BYTES: Final = 16_384
#: The option kinds the Agent Client Protocol names, those that allow and those that
#: reject, the one-time answer first.
_ALLOW: Final = ("allow_once", "allow_always")
_REJECT: Final = ("reject_once", "reject_always")

#: The fields of the value, in the order an item gives them.
FIELDS: Final = (
    "kind",
    "status",
    "input",
    "input_truncated",
    "diffs",
    "diffs_truncated",
    "locations",
    "locations_truncated",
    "output_truncated",
    "output_bytes",
)
#: The long ones, which only the live stream's record holds.
LONG: Final = ("input", "diffs", "locations")
#: Whether any of each long one is left out. All are null for a call nothing is held of.
FLAGS: Final = tuple(f"{name}_truncated" for name in LONG)
#: Those a chat's row keeps. The others are only in the live stream.
SAVED: Final = ("kind", "status")
#: The most bytes they add to one row of the chat's file. The longest value takes 116: a
#: kind of :data:`MAX_WORD_CHARS` ASCII characters and ``in_progress``, with their names.
MAX_SAVED_BYTES: Final = 128


def max_bytes() -> int:
    """The bound of one call's input, and of its edits together."""
    from kiro_crew.dashboard.chat_utils import _MAX_TOOL_FIELD

    return _MAX_TOOL_FIELD


def max_edit_bytes() -> int:
    """The bound of one call's edits together, and of its locations. It protects the memory
    of the turn's stream record, with the number the gateway already has for one row of a
    chat it keeps built between two writes."""
    from kiro_crew.dashboard.chat_persistence import _ENTRY_MAX_CACHEABLE_BYTES

    return _ENTRY_MAX_CACHEABLE_BYTES


#: A mark the redactor leaves where it took something out. It holds no bracket, so an
#: unclosed one ends the match at the next: a text full of them is read once.
_MARK = re.compile(r"\[(?:REDACTED|redacted)[^\[\]]*\]")
#: What JSON text can hold between two values that are looked for (:class:`_Whole`).
_BETWEEN = re.compile(r"(?:[\s,:\[\]{}]|null|true|false)*")


def scan(text: str) -> str:
    """*text* as every reader of these fields gets it: ``security.redact`` in full,
    whatever the owner's redaction setting. The one redaction of this module."""
    from kiro_crew.security import redact
    from kiro_crew.security.redaction_switch import always_scan

    with always_scan():
        return redact(text)


def shown_id(call: object) -> str | None:
    """The id *call* of a tool call as the owner is shown it, or ``None`` for no id. The
    stream, the chat's items and an approval all give this one form, so the same call has
    the same id in each. The dashboard's own rows keep the id their reader may see, which
    for a credential-shaped id differs while the owner's redaction is off.

    Two ids of one turn can have the same form. Neither call then has any of
    :data:`FIELDS`, and an approval raised once that is known names no call
    (``chat_tool_data``): it could not say which one it is for."""
    return scan(call) if isinstance(call, str) and call else None


class _Unsettled(ValueError):
    """The value cannot be shown."""


def _text_of(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, indent=indent)


def _plain(value: Any, left: list[int], depth: int = 0) -> Any:
    """*value* as plain JSON. *left* holds how many more keys and values it may have.
    Raises :class:`_Unsettled` past that, or deeper than :data:`MAX_DEPTH`."""
    left[0] -= 1
    if left[0] < 0:
        raise _Unsettled
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else DROPPED  # JSON has no such number.
    if not isinstance(value, (list, tuple, dict)):
        return DROPPED
    if depth >= MAX_DEPTH:
        raise _Unsettled
    if isinstance(value, dict):
        left[0] -= len(value)
        return {str(key): _plain(item, left, depth + 1) for key, item in value.items()}
    return [_plain(item, left, depth + 1) for item in value]


class _Whole:
    """The whole value redacted as one text, read from its start to its end.

    The redactor keeps the order of what it leaves, so what is left of each value is
    found after what is left of the one before it. Right after one that was found whole
    the next must follow at once: one that does not was taken out, and the same text
    further on is another value's. Past a part that was taken out the next is searched."""

    def __init__(self, text: str) -> None:
        self.text = scan(text)
        self.unchanged = self.text == text
        self._at = 0
        self._missing = 0
        self._next = True

    def skip(self) -> None:
        """Go past a value that is not looked for: the redactor may have changed it."""
        self._next = False

    def holds(self, written: str) -> bool:
        """Whether every part of *written*, JSON text, outside a mark comes next."""
        at, parts = self._at, _MARK.split(written)
        for part in parts:
            if self._next:
                between = _BETWEEN.match(self.text, at)
                found = between.end() if between else at
                if not self.text.startswith(part, found):
                    found = -1
                self._next = False
            else:
                found = self.text.find(part, at)
            if found < 0:
                self._missing += 1
                if self._missing > MAX_MISSING:
                    raise _Unsettled
                return False
            at = found + len(part)
        self._at = at
        self._next = len(parts) == 1
        return True


def _beside_key(key: str, value: Any) -> Any:
    """*value*, a scalar, as the redactor leaves it beside its *key*: a password is known
    by its name."""
    try:
        parsed = json.loads(scan(_text_of({key: value})))
    except ValueError:
        return DROPPED
    left = parsed.get(key) if isinstance(parsed, dict) and len(parsed) == 1 else None
    return left if isinstance(left, str) else DROPPED


def _scalar(value: Any, whole: _Whole, key: str | None = None) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if value == DROPPED:
        whole.skip()
        return value
    if isinstance(value, str):
        shown: Any = scan(value)
    else:
        shown = value if scan(str(value)) == str(value) else DROPPED
    if shown == DROPPED or whole.holds(_text_of(shown)):
        return shown
    if key is not None:
        shown = _beside_key(key, shown)
        if isinstance(shown, str) and _MARK.search(shown) and whole.holds(_text_of(shown)[1:-1]):
            return shown
    return DROPPED


def _walk(value: Any, whole: _Whole) -> Any:
    if isinstance(value, list):
        return [_walk(item, whole) for item in value]
    if not isinstance(value, dict):
        return _scalar(value, whole)
    out: dict[str, Any] = {}
    used: dict[str, int] = {}
    for raw_key, item in value.items():
        shown = scan(raw_key)
        if not whole.holds(f"{_text_of(shown)}:"):
            shown = DROPPED
        key, again = shown, used.get(shown, 2)
        while key in out:  # Two names redacted to one: both values stay.
            key = f"{shown} ({again})"
            again += 1
        used[shown] = again
        if isinstance(item, (dict, list)):
            out[key] = _walk(item, whole)
        else:
            out[key] = _scalar(item, whole, shown)
    return out


def _settle(value: Any, left: list[int] | None = None) -> Any:
    """*value* with the smallest part the redactor would still change dropped. *left* holds
    how many more characters may be scanned for it: each level is scanned again, so a deep
    value would cost many times its size. Raises :class:`_Unsettled` past that."""
    text = _text_of(value, indent=2)
    left = [max(SETTLE_TIMES * len(text), SETTLE_CHARS)] if left is None else left
    if value == DROPPED or _is_settled(text, left):
        return value
    if isinstance(value, dict):
        value = {key: _settle_named(key, item, left) for key, item in value.items()}
    elif isinstance(value, list):
        value = [_settle(item, left) for item in value]
    else:
        return DROPPED
    return value if _is_settled(_text_of(value, indent=2), left) else DROPPED


def _settle_named(key: str, value: Any, left: list[int]) -> Any:
    """:func:`_settle` of *value*, a scalar beside its *key*: under the name of a password
    the redactor takes the rest of a value too, and its own mark."""
    if isinstance(value, (dict, list)):
        return _settle(value, left)
    settled = _is_settled(_text_of({key: value}, indent=2), left)
    return value if settled else _beside_key(key, value)


def _is_settled(text: str, left: list[int]) -> bool:
    left[0] -= len(text)
    if left[0] < 0:
        raise _Unsettled
    return scan(text) == text


def _bytes(value: Any) -> int:
    return len(_text_of(value).encode("utf-8", "surrogatepass"))


def _shown(value: Any) -> Any:
    """The JSON *value* redacted, or ``None`` when none of it can be shown. The one way
    every long field takes: counted, weighed, then scanned whole. Its caller cuts what
    this gives, never what it asks for."""
    try:
        plain = _plain(value, [MAX_VALUES])
        # Weighed before the scan, so a value no reader gets costs no scan.
        if _bytes(plain) > max_bytes():
            return None
        whole = _Whole(_text_of(plain, indent=2))
        shown = _walk(plain, whole)
        if not (whole.unchanged and shown == plain):
            # The same text as the one just scanned needs no second scan.
            shown = _settle(shown)
        return shown if _bytes(shown) <= max_bytes() else None
    except (RecursionError, ValueError, TypeError):
        return None


def redacted_input(value: dict[str, Any]) -> dict[str, Any] | None:
    """The input object *value* redacted, or ``None`` when no part of it can be shown."""
    shown = _shown(value)
    return shown if isinstance(shown, dict) else None


def _rows(shown: Any, count: int) -> list[dict[str, Any]]:
    """*shown*, what :func:`_shown` gave for a list of *count* objects, one dict each: an
    empty one for an object the redactor could not settle."""
    held = shown if isinstance(shown, list) else [None] * count
    return [row if isinstance(row, dict) else {} for row in held]


def _path(value: Any) -> str | None:
    return value if isinstance(value, str) and len(value) <= MAX_PATH_CHARS else None


def _edits(
    edits: Iterable[tuple[str | None, str | None, str | None]],
) -> tuple[list[dict[str, Any]], bool]:
    """The *edits* (path, old text, new text) redacted together, then cut, and whether any
    of them is left out. When they
    cannot be scanned together no text is shown, and the paths are only as scanned
    together: not when a text holds the header of a private key, whose lines could go on
    in the paths, and not when the paths alone cannot be scanned."""
    given = asked = [{"path": path, "old_text": old, "new_text": new} for path, old, new in edits]
    texts = ("old_text", "new_text")
    shown = _shown(asked)
    if shown is None:
        if not any("PRIVATE KEY" in (edit[name] or "") for edit in asked for name in texts):
            shown = _shown([{"path": edit["path"]} for edit in asked])
        asked = [{"path": edit["path"] if shown else None} for edit in asked]
    out, used = [], 0
    for edit, seen in zip(asked[:MAX_ENTRIES], _rows(shown, len(asked))):
        row = {
            name: None if edit.get(name) is None else seen.get(name, DROPPED)
            for name in ("path", *texts)
        }
        row["path"] = _path(row["path"])
        cost = _bytes(row["old_text"]) + _bytes(row["new_text"])
        if used + cost > max_edit_bytes():
            row["old_text"] = row["new_text"] = None
        else:
            used += cost
        out.append(row)
    return out, _cut(given, out)


def _cut(given: list[dict[str, Any]], out: list[dict[str, Any]]) -> bool:
    """Whether *out*, the shown rows of *given*, leaves out a row or a value of one."""
    return len(out) < len(given) or any(
        row[name] is None and value is not None
        for asked, row in zip(given, out)
        for name, value in asked.items()
    )


def _places(
    places: Iterable[tuple[str | None, int | None]],
) -> tuple[list[dict[str, Any]] | None, bool]:
    """The *places* (path, line) redacted together, then cut, and whether any of them is
    left out. ``None`` when none can stay: an empty list would say none was given."""
    asked = [{"path": path, "line": line} for path, line in places if path is not None]
    shown = _shown(asked)
    if shown is None:
        return None, True
    out: list[dict[str, Any]] = []
    used = 0
    for seen in _rows(shown, len(asked)):
        path = _path(seen.get("path", DROPPED))
        if path is None or len(out) == MAX_ENTRIES:
            continue
        place = {"path": path, "line": _count(seen.get("line"))}
        cost = _bytes(place)
        if used + cost <= max_edit_bytes():
            used += cost
            out.append(place)
    cut = _cut(asked, out)
    return (out or None if cut else out), cut


def _word(value: str) -> str:
    if len(value) > MAX_PATH_CHARS:
        return DROPPED  # No word is this long, and it is read on the event loop.
    return _short(scan(value), MAX_WORD_CHARS)


def _short(word: str, limit: int) -> str:
    return word if len(word) <= limit else word[: limit - 1] + CUT


def stop_word(value: object) -> str | None:
    """The engine's own stop reason *value* as the owner is shown it."""
    return _word(value) if isinstance(value, str) and value else None


def shown_facts(facts: ToolCallFacts) -> tuple[dict[str, Any], dict[str, int]]:
    """The fields *facts* gave, redacted and bounded, and the bytes each long one among
    them takes; an empty one takes none. A field the frame left out is not in the answer. Blocks:
    it scans every text."""
    out: dict[str, Any] = {}
    if facts.kind is not None:
        out["kind"] = _word(facts.kind)
    if facts.status is not None:
        out["status"] = facts.status or None
    if facts.raw_input is not None:
        shown = redacted_input(facts.raw_input)
        out["input"], out["input_truncated"] = shown, shown is None
    if facts.diffs is not None:
        out["diffs"], out["diffs_truncated"] = _edits(facts.diffs)
    if facts.locations is not None:
        out["locations"], out["locations_truncated"] = _places(facts.locations)
    if facts.output_truncated is not None:
        out["output_truncated"], out["output_bytes"] = facts.output_truncated, facts.output_bytes
    return out, {name: _bytes(out[name]) for name in LONG if out.get(name)}


def merged(held: dict[str, Any] | None, patch: dict[str, Any]) -> dict[str, Any]:
    """*held* with the later frame's *patch*, as a new dict. An empty input a later frame
    repeats says nothing of the one it sent before, kept or too large to keep."""
    out = {**(held or {}), **patch}
    if held and patch.get("input") == {} and (held.get("input") or held.get("input_truncated")):
        out["input"], out["input_truncated"] = held["input"], held.get("input_truncated", False)
    return out


def fitted(patch: dict[str, Any], sizes: dict[str, int], room: int) -> tuple[dict[str, Any], int]:
    """*patch* for a holder with *room* bytes left, and the bytes it takes of them. *sizes*
    are those of its long fields (:func:`shown_facts`). Each is weighed on its own, the
    smallest first. One that does not fit is null with its flag true, but edits keep their
    paths when these fit. The null takes the place of an earlier value too: that is not
    what the engine says now."""
    out, used = {**patch}, 0
    for name in sorted(sizes, key=lambda name: sizes[name]):
        value, cost = out[name], sizes[name]
        if used + cost > room:
            out[f"{name}_truncated"] = True
            value = None
            if name == "diffs":
                value = [{**edit, "old_text": None, "new_text": None} for edit in out[name]]
            cost = _bytes(value) if value else 0
            if used + cost > room:
                value, cost = None, 0
        out[name] = value
        used += cost
    return out, used


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _count(value: Any) -> int | None:
    good = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if good else None


def fields(data: object) -> dict[str, Any]:
    """Every field of :data:`FIELDS`, ``None`` for one *data* does not hold. A flag of
    :data:`FLAGS` it does not hold is false, and ``None`` only when *data* is no value."""
    if not isinstance(data, dict):
        return dict.fromkeys(FIELDS)
    return {name: data.get(name, False if name in FLAGS else None) for name in FIELDS}


def to_save(data: dict[str, Any]) -> dict[str, str]:
    """What the call's row keeps of *data*: its :data:`SAVED` fields that are said, at most
    :data:`MAX_SAVED_BYTES` in the chat's file. A kind that does not fit is cut."""
    out = {name: data[name] for name in SAVED if data.get(name)}
    # As ``history_append`` writes a row: a character past ASCII takes six bytes or more.
    while len(json.dumps({META_KEY: out})) > MAX_SAVED_BYTES:
        out["kind"] = _short(out["kind"], len(out["kind"]) - 1)
    return out


def saved_fields(data: object) -> dict[str, Any]:
    """:func:`fields` of a value read back from a saved row, which holds only
    :data:`SAVED`: every other field is ``None``. A row can be edited on disk, so only a
    value of the right shape is given, and the kind is redacted again."""
    held = data if isinstance(data, dict) else {}
    kind, status = held.get("kind"), held.get("status")
    return {
        **fields(None),
        "kind": _word(kind) if isinstance(kind, str) else None,
        "status": status if isinstance(status, str) and status in ACP_TOOL_STATUSES else None,
    }


_VALUE = rf'"{META_KEY}": \{{(?:"(?:[^"\\]|\\.)*"|[^"{{}}])*\}}'
#: The value :func:`to_save` gives, as a line of the file holds it: an object of strings,
#: with the comma before it, or after it when it comes first.
_KEPT = re.compile(rf", {_VALUE}|{_VALUE}(?:, )?")


def without_tool_data(meta: Any) -> Any:
    """A row's *meta* without :data:`META_KEY`; the same object when it holds none."""
    if not isinstance(meta, dict) or META_KEY not in meta:
        return meta
    return {key: value for key, value in meta.items() if key != META_KEY}


def rows_without_tool_data(rows: Iterable[Any]) -> list[Any]:
    """Saved or live *rows* for a reader that is not the owner's Crew API, each without
    :data:`META_KEY`. The rows given are not changed: a transcript read is shared."""
    return [
        (
            {**row, "meta": without_tool_data(row["meta"])}
            if isinstance(row, dict)
            and isinstance(row.get("meta"), dict)
            and META_KEY in row["meta"]
            else row
        )
        for row in rows
    ]


def line_without_tool_data(line: str) -> str:
    """One *line* of a transcript file, as :func:`rows_without_tool_data` gives its row.
    What the save wrote is taken out of the text, so the rest of the line stays as it is,
    also of one cut short. For a value of another shape the row is written again, or, when
    it cannot be read, given only up to the key."""
    line = _KEPT.sub("", line)
    at = line.find(f'"{META_KEY}"')
    if at < 0:
        return line
    end = "\n" if line.endswith("\n") else ""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return line[:at] + end
    # Escaped, as the save writes a row: half of a character pair has no UTF-8 form.
    return json.dumps(rows_without_tool_data([row])[0]) + end


def _pair(kinds: list[Any]) -> list[int]:
    """The places in *kinds* of the options that answer an approval: the first that allows
    and the first that rejects, a one-time one before a lasting one. An option whose kind
    is none of the four words is neither: its label is not read for one."""
    found = (
        next((kinds.index(kind) for kind in group if kind in kinds), None)
        for group in (_ALLOW, _REJECT)
    )
    return sorted(at for at in found if at is not None)


def _fitted(rows: list[dict[str, Any]], pair: list[int]) -> list[dict[str, Any]]:
    """*rows*, redacted options, cut to :data:`MAX_ENTRIES` and :data:`MAX_OPTIONS_BYTES`.
    Those at *pair* always stay. Long labels go first, the longest first and the pair's
    last, then other options from the end, then an id of the pair."""
    others = [at for at in range(len(rows)) if at not in pair]
    kept = {*pair, *others[: MAX_ENTRIES - len(pair)]}
    over = _bytes([rows[at] for at in sorted(kept)]) - MAX_OPTIONS_BYTES
    others = [at for at in others if at in kept]
    null = _bytes(None)

    def _drop(name: str, places: list[int]) -> None:
        nonlocal over
        for at in sorted(places, key=lambda at: -_bytes(rows[at][name])):
            cost = _bytes(rows[at][name]) - null
            if over <= 0 or cost <= 0:
                return
            rows[at] = {**rows[at], name: None}
            over -= cost

    _drop("label", others)
    _drop("label", pair)
    while over > 0 and others:
        at = others.pop()
        kept.discard(at)
        over -= _bytes(rows[at]) + len(", ")
    _drop("id", pair)
    return [rows[at] for at in sorted(kept)]


def _answered_as(option: dict[str, Any]) -> str | None:
    """The kind the gateway answers the engine's *option* as: the engine's own, else the one
    its id or behavior was read as (``AcpEvent.engine_options``)."""
    return _str(option.get("kind")) or _str(option.get("read_as"))


def kinds_that_answer(options: object) -> list[dict[str, str | None]] | None:
    """The least that is shown of the engine's *options*: the kinds of the two that answer
    (:func:`_pair`, :func:`_answered_as`), words of the protocol, with no id and no label.
    ``None`` when none is known to answer: an empty list would say none was offered."""
    held = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    kinds = [_answered_as(option) for option in held]
    return [{"id": None, "kind": kinds[at], "label": None} for at in _pair(kinds)] or None


def shown_options(options: object) -> tuple[list[dict[str, str | None]] | None, bool | None]:
    """The engine's *options* (``AcpEvent.engine_options``) as the owner is shown them, and
    whether any of it was left out for its size; ``None`` and false when it offered none.

    The list is scanned whole, then cut (:func:`_fitted`), and always keeps the option
    that allows and the one that rejects (:func:`_pair`), so the owner sees how the
    approval can be answered. When the list is too large to scan only their kinds are
    given, words of the protocol. In a list that is cut these two always have a kind, the
    one they are answered as. A cut that leaves no option gives ``None``. For display only: an answer is ``allow`` or ``deny``,
    and the engine is sent the id its own request holds. Blocks when the list is long."""
    held = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    if not held:
        return None, False
    names = ("id", "kind", "label")
    pair = _pair([_answered_as(option) for option in held])
    shown = _shown([{name: _str(option.get(name)) for name in names} for option in held])
    if shown is None:
        return kinds_that_answer(held), True
    rows = [{name: seen.get(name, DROPPED) for name in names} for seen in _rows(shown, len(held))]
    for row, option in zip(rows, held):
        if option.get("kind") in (*_ALLOW, *_REJECT):
            row["kind"] = option["kind"]  # One of the protocol's four words holds no secret.
    if len(rows) <= MAX_ENTRIES and _bytes(rows) <= MAX_OPTIONS_BYTES:
        return rows, False
    for at in pair:
        rows[at]["kind"] = _answered_as(held[at])
    return _fitted(rows, pair) or None, True


@dataclass(frozen=True)
class ApprovalAsk:
    """What the owner is shown of the request behind one waiting tool approval."""

    #: The call it is for (:func:`shown_id`).
    tool_call_id: str | None = None
    options: list[dict[str, str | None]] | None = None
    options_truncated: bool | None = None
    #: Whether the engine named a call that :attr:`tool_call_id` leaves out. Like
    #: :attr:`options_truncated`, ``None`` when nothing is held of the request.
    tool_call_id_truncated: bool | None = None
    #: What stays of the options for a holder with no room (:func:`kinds_that_answer`).
    least: list[dict[str, str | None]] | None = None


#: What is held of each waiting tool approval, by the future that waits on its answer.
#: Kept off the permission row: a client's frame carries that row.
_ASKS: weakref.WeakKeyDictionary[Any, ApprovalAsk] = weakref.WeakKeyDictionary()


def hold_ask(future: Any, ask: ApprovalAsk) -> None:
    """Keep *ask* with the approval that waits on *future*."""
    _ASKS[future] = ask


def ask_of(future: Any, call: object = None) -> ApprovalAsk:
    """What is held for the approval that waits on *future*; for one that holds nothing,
    only the id of its *call*."""
    found = _ASKS.get(future) if future is not None else None
    return found if found is not None else ApprovalAsk(tool_call_id=shown_id(call))
