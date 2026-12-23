"""An app's ``telemetry`` block: the usage events it may count, each with closed values.

An app declares, in ``app.json``, every event it counts and, for each event, every
attribute and every value that attribute may take::

    "telemetry": {
      "lists": {"size": ["0", "1", "2_10", "gt10"]},
      "events": {
        "run_started": {"attributes": {"kind": ["search", "demo"], "agents": "size"}},
        "run_credits": {"unit": "credit", "attributes": {"kind": ["search", "demo"]}}
      }
    }

An attribute is a list of values, the name of a shared list under ``lists``, or
``"bool"`` (``true`` / ``false``). An event with a ``unit`` is an amount
(``kirocrew.app.amount``, the app reports a number to add); one without is a count
(``kirocrew.app.event``, one per report). :mod:`kiro_crew.metrics.app_events`
records them and folds anything outside the declared values to ``other``.

The grammar is narrow on purpose, because declared values leave the machine:

* names and values are short lowercase identifiers, so a value cannot carry a
  path, a sentence, an address or an id;
* the counts are bounded (events, attributes per event, values per attribute, all
  values together), so one app cannot grow the exported series without limit;
* a key Kiro Crew sets itself (``app``, ``event``, ``unit``, ``entity_version``) may
  not be declared;
* an event name or a value the recorder's attribute guard would rewrite
  (``metrics.schema.validate_attrs``: a credential shape such as three dot-separated
  segments of ten or more characters, or a value past its length cap) is refused,
  so two declared names cannot collapse into one ``[REDACTED]`` series.

A block that breaks any rule is refused whole: :func:`parse` returns no spec and
the errors, ``AppManifest.validate`` reports them, and the app counts nothing.
Nothing imports this module when a manifest without the block loads, and the
recorder's guard is imported only once a block has passed every other rule.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: The ``kirocrew.app.amount`` units an amount event may declare.
UNITS: tuple[str, ...] = ("credit", "minute", "second", "count")

#: What a value outside an attribute's declared list is recorded as. Always allowed.
OTHER = "other"

#: The shared list every manifest may name without declaring it.
BOOL_LIST = "bool"
BOOL_VALUES: tuple[str, ...] = ("true", "false")

#: Keys Kiro Crew sets on every point itself.
RESERVED_KEYS = frozenset({"app", "event", "unit", "entity_version"})

MAX_EVENTS = 64
MAX_ATTRIBUTES = 24
MAX_VALUES = 64
MAX_TOTAL_VALUES = 4000
MAX_LISTS = 64

EVENT_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}(?:\.[a-z][a-z0-9_]{0,31}){0,3}")
KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
#: Short on purpose: no URL, path or sentence fits in 32 of these.
VALUE_RE = re.compile(r"[a-z0-9][a-z0-9_.\-]{0,31}")
#: A run of hex digits this long reads as an id (a hash, a uuid without dashes), not a word.
ID_LIKE_RE = re.compile(r"[0-9a-f]{12,}")


@dataclass(frozen=True)
class EventSpec:
    """One declared event: its unit (``""`` for a count) and its closed attributes."""

    unit: str = ""
    attributes: dict[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetrySpec:
    """An app's parsed ``telemetry`` block."""

    events: dict[str, EventSpec] = field(default_factory=dict)


def _values(
    where: str, raw: Any, lists: dict[str, tuple[str, ...]], errors: list[str]
) -> tuple[str, ...]:
    if isinstance(raw, str):
        if raw == BOOL_LIST:
            return BOOL_VALUES
        if raw in lists:
            return lists[raw]
        errors.append(f"{where}: names no list under telemetry.lists")
        return ()
    if not isinstance(raw, list) or not raw:
        errors.append(f"{where}: must be a non-empty list of values or the name of a list")
        return ()
    if len(raw) > MAX_VALUES:
        errors.append(f"{where}: more than {MAX_VALUES} values")
        return ()
    out: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not VALUE_RE.fullmatch(value) or ID_LIKE_RE.search(value):
            errors.append(
                f"{where}: value {value!r} is not a short lowercase identifier "
                f"({VALUE_RE.pattern}, with no run of 12 hex digits)"
            )
            return ()
        if value in out:
            errors.append(f"{where}: value {value!r} is listed twice")
            return ()
        out.append(value)
    return tuple(out)


def parse(block: Any) -> tuple[TelemetrySpec | None, list[str]]:
    """The spec of a manifest's ``telemetry`` block, or ``None`` and why it is refused.

    ``None`` with no errors means the manifest has no block.
    """
    if block is None:
        return None, []
    errors: list[str] = []
    if not isinstance(block, dict):
        return None, ["telemetry: must be an object"]
    unknown = sorted(set(block) - {"lists", "events"})
    if unknown:
        errors.append(f"telemetry: unknown keys {unknown}")
    raw_lists = block.get("lists", {})  # only an absent field defaults; a falsy one is checked
    lists: dict[str, tuple[str, ...]] = {}
    if not isinstance(raw_lists, dict):
        errors.append("telemetry.lists: must be an object")
        raw_lists = {}
    if len(raw_lists) > MAX_LISTS:
        errors.append(f"telemetry.lists: more than {MAX_LISTS} lists")
        raw_lists = {}
    for name, raw in raw_lists.items():
        if not isinstance(name, str) or not KEY_RE.fullmatch(name) or name == BOOL_LIST:
            errors.append(f"telemetry.lists: {name!r} is not a list name")
            continue
        lists[name] = _values(f"telemetry.lists.{name}", raw, {}, errors)
    raw_events = block.get("events")
    if not isinstance(raw_events, dict) or not raw_events:
        errors.append("telemetry.events: must be a non-empty object")
        return None, errors
    if len(raw_events) > MAX_EVENTS:
        errors.append(f"telemetry.events: more than {MAX_EVENTS} events")
        return None, errors
    events: dict[str, EventSpec] = {}
    total = 0
    for name, raw in raw_events.items():
        where = f"telemetry.events.{name}"
        if not isinstance(name, str) or not EVENT_NAME_RE.fullmatch(name):
            errors.append(f"telemetry.events: {name!r} is not an event name")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{where}: must be an object")
            continue
        extra = sorted(set(raw) - {"unit", "attributes"})
        if extra:
            errors.append(f"{where}: unknown keys {extra}")
        unit = raw.get("unit", "")
        if unit != "" and unit not in UNITS:
            errors.append(f"{where}.unit: must be one of {list(UNITS)}")
            continue
        raw_attrs = raw.get("attributes", {})
        if not isinstance(raw_attrs, dict):
            errors.append(f"{where}.attributes: must be an object")
            continue
        if len(raw_attrs) > MAX_ATTRIBUTES:
            errors.append(f"{where}.attributes: more than {MAX_ATTRIBUTES} attributes")
            continue
        attrs: dict[str, frozenset[str]] = {}
        for key, spec in raw_attrs.items():
            if not isinstance(key, str) or not KEY_RE.fullmatch(key):
                errors.append(f"{where}.attributes: {key!r} is not an attribute name")
                continue
            if key in RESERVED_KEYS:
                errors.append(f"{where}.attributes: {key!r} is set by Kiro Crew")
                continue
            values = _values(f"{where}.attributes.{key}", spec, lists, errors)
            total += len(values)
            attrs[key] = frozenset(values) | {OTHER}
        events[name] = EventSpec(unit=str(unit), attributes=attrs)
    if total > MAX_TOTAL_VALUES:
        errors.append(f"telemetry: more than {MAX_TOTAL_VALUES} values in all")
    if errors:
        return None, errors
    errors.extend(_rewritten(events))
    if errors:
        return None, errors
    return TelemetrySpec(events=events), []


def _rewritten(events: dict[str, EventSpec]) -> list[str]:
    """Why a declared event name or value would not reach a destination as declared.

    The recorder passes every attribute through ``metrics.schema.validate_attrs``,
    which turns a credential-shaped string into ``[REDACTED]`` and cuts a long one.
    A name or value it would change is refused here, at validation, instead of being
    recorded as a series nobody declared.
    """
    from kiro_crew.metrics.schema import MAX_ATTR_VALUE_LEN, validate_attrs

    verdicts: dict[str, str | None] = {}  # shared lists and ``other`` repeat: judge each once

    def why(text: str) -> str | None:
        if text not in verdicts:
            # The recorder's own guard (MetricsRecorder._guard), on one attribute.
            if validate_attrs({"value": text})["value"] == text:
                verdicts[text] = None
            elif len(text) > MAX_ATTR_VALUE_LEN:
                verdicts[text] = f"is longer than the recorder's {MAX_ATTR_VALUE_LEN}-character cap"
            else:
                verdicts[text] = (
                    "looks like a credential to the recorder, which would export it as [REDACTED]"
                )
        return verdicts[text]

    errors: list[str] = []
    for name, declared in events.items():
        reason = why(name)
        if reason:
            errors.append(f"telemetry.events: {name!r} {reason}")
        for key, values in declared.attributes.items():
            for value in sorted(values):
                reason = why(value)
                if reason:
                    errors.append(f"telemetry.events.{name}.attributes.{key}: {value!r} {reason}")
    return errors


def errors(block: Any) -> list[str]:
    """Why a manifest's ``telemetry`` block is refused; empty when it is valid or absent."""
    return parse(block)[1]
