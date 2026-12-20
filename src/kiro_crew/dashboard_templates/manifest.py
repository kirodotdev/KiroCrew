"""The run-time template format every dynamic dashboard shares.

A template is a directory with two files:

``manifest.json``
    ``id``, ``version`` (positive int), ``title``, ``description``, ``source``
    (one of :data:`SOURCES`) and ``fields``: field name -> field spec.
``template.html``
    A body fragment. Each value sits on an element carrying
    ``data-dashboard-field="<name>"``; scripts may read the same values from
    ``window.kirocrew.fields`` to draw charts.

A field spec is ``{"type": ..., "source": ...}``. ``type`` is one of
:data:`FIELD_TYPES`. ``source`` says where the value comes from:

``{"fold": "<name>", "path": "a.b.c"}``
    A crew-log fold, read through the bus subscription rather than by refolding the
    log. ``path`` walks the rendered fold value.

    The fold is session-, slot- or tree-keyed. A TREE-keyed fold joins the logs of many
    slots, so no bus scope keys it and it cannot be pushed: it is read at page load and
    on refetch instead (see :data:`~kiro_crew.crew_log.projection.TREE_PROJECTION_NAMES`
    and :func:`~kiro_crew.dashboard_feed.scope_for`). It is bound the same way; only
    when the value arrives differs.
``{"agentic": true}``
    The agent writes the value itself (an agentic fold). The page marks it.

An agentic field may also declare the SHAPE of its value beside ``type``, because a
top-level type alone lets a write land that the page cannot draw -- an array of rows
whose keys the page never reads is still an array. The shape keys are:

``items``
    For an ``array``: the shape every element must have.
``properties`` / ``required``
    For an ``object``: the keys it may carry, each with its own shape, and the ones
    it must carry. A key not listed is refused.
``values``
    For an ``object`` keyed by ids the template cannot list (a task id, a board id):
    the shape every value must have. Exclusive with ``properties``.
``enum``
    For a ``string`` or ``number``: the only values the page knows how to draw.

A nested shape is ``{"type": ...}`` plus the same keys, and nothing else.

An agentic field may also declare ``upkeep``: ``{"means", "when", "how"}``, three
short sentences, plus an optional ``helper`` -- a file under the template's own
``helpers/`` that fetches data the crew log does not hold and prints a ready
``dashboard_write`` payload. ``dashboard_upkeep`` turns them into the crewmate's
upkeep skill. A fold field has no upkeep: the fold writes it. Only a ``builtin``
template names a helper, because a helper is code and this format carries none.

An agentic field may also declare ``stale_after_s``: how many seconds a written value
stays current before the page marks it "may be out of date" and the crewmate's turn
names it, ``0`` for a value that never goes stale. Beside ``upkeep``, not inside it,
so a field can set the one without writing the three sentences of the other. Absent
means the default, ``dashboard_agentic.AGENTIC_STALE_AFTER_DEFAULT_S``.

This is declarative on purpose: a user template carries no code, so the gateway can
load one at run time without running anything an agent wrote. Built-in templates use
the same format, so one loader, one parity check and one registry serve all three
sources.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Iterable, Mapping

from kiro_crew.crew_log.entry_types import CUSTOM_MAX_AGE_MAX_S, CUSTOM_MAX_AGE_MIN_S
from kiro_crew.crew_log.projection import (
    SESSION_FOLD_NAMES,
    SLOT_PROJECTION_NAMES,
    TREE_PROJECTION_NAMES,
)
from kiro_crew.dashboard_templates.parity import ExtractionRefused, html_fields
from kiro_crew.dashboard_templates.shown import (
    ITEMS_SHOWN,
    NAME_SHOWN,
    kept_problems,
    shown,
    shown_list,
)
from kiro_crew.user_json import loads_user_json

__all__ = [
    "FIELD_TYPES",
    "FOLD_NAMES",
    "FieldSpec",
    "ManifestError",
    "PACKAGE_FOLD_NAMES",
    "Shape",
    "TemplateManifest",
    "Upkeep",
    "load_template",
    "parse_checked",
    "parse_manifest",
]

#: Every name set below is checked with ``in``, which HASHES the candidate, so each test
#: needs a string first: a manifest may carry a list or an object where a name belongs,
#: and an unhashable candidate would raise out of the loader instead of becoming a refusal.
FIELD_TYPES: Final[frozenset[str]] = frozenset({"number", "string", "boolean", "array", "object"})
#: Every fold a template may bind, built from the kernel's sets so a new fold needs no
#: edit here. A template's reader, :func:`~kiro_crew.dashboard_feed.DashboardFeed`,
#: reaches a fold by its bus scope, so only the two SCOPED families are in; a tree fold
#: would only ever draw the stale band.
FOLD_NAMES: Final[frozenset[str]] = frozenset(SESSION_FOLD_NAMES) | frozenset(SLOT_PROJECTION_NAMES)
#: The same question for a dashboard PACKAGE. Separate from :data:`FOLD_NAMES` because
#: the readers differ: a package's page is drawn by ``member_dashboard_fields.LivePage``,
#: which READS tree folds, while a template's ``member_dashboard._render`` feed only
#: subscribes by scope, so a tree binding there would be missing on every read.
PACKAGE_FOLD_NAMES: Final[frozenset[str]] = FOLD_NAMES | frozenset(TREE_PROJECTION_NAMES)
#: Where a manifest came from. Every value names a template DIRECTORY, which is what
#: lets two consumers read this word and both be right: ``instance.RENDERABLE_SOURCES``
#: gates whether a page may EXECUTE, and the catalogue's scan checks a directory's
#: declared source against where the directory actually sits.
#:
#: A manifest synthesized from an agent-composed dashboard package uses ``"package"``
#: (``member_dashboard_fields.package_manifest``): it has no directory and no page, so it
#: must not pass for a template a person wrote. That value is deliberately NOT in this
#: set: both consumers would then accept it from a manifest on disk, which nothing
#: legitimate ever writes.
SOURCES: Final[frozenset[str]] = frozenset({"builtin", "user", "shared"})
#: ``\Z``, never ``$``: Python's ``$`` also matches before a TRAILING NEWLINE, so
#: ``"report\n"`` would pass and sit beside ``report`` as a look-alike directory and
#: registry key. Field names and fold paths are anchored the same way.
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*\Z")
#: The fields a template card carries: the agent-composed package's own ceiling,
#: ``artifact_store.dashboard_package.MAX_MODEL_FIELDS``, which the frame's document
#: budget is sized from (``dashboard_frame.MAX_PAGE_BYTES``). Spelled here rather than
#: imported so this loader stays clear of the artifact store; a test pins the two
#: equal. A manifest declaring more still loads: the first ``MAX_FIELDS`` in manifest
#: order are kept, the rest are counted in :attr:`TemplateManifest.left_out_count` and
#: the first :data:`LEFT_OUT_SAMPLE` of them named in :attr:`TemplateManifest.left_out`.
MAX_FIELDS: Final[int] = 64
#: How many left-out names a manifest keeps. The count is exact; the names are a
#: sample, because a manifest may declare any number past the ceiling and every reply
#: and log line that names them would otherwise grow with it.
LEFT_OUT_SAMPLE: Final[int] = 20
#: The keys a shape may carry beside ``type``.
SHAPE_KEYS: Final[frozenset[str]] = frozenset({"items", "properties", "required", "values", "enum"})
#: A key inside an object value. Wider than a field name because the page reads
#: whatever key the template names, but still anchored and bounded.
_PROPERTY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
#: How deep a declared shape may nest. Matches the write path's own depth bound
#: (``dashboard_agentic.AGENTIC_VALUE_DEPTH``), so no shape asks for a value the
#: write path would refuse as too deep.
MAX_SHAPE_DEPTH: Final[int] = 8
#: How many values one ``enum`` may list.
MAX_ENUM: Final[int] = 32
#: Longest ``upkeep`` sentence.
MAX_UPKEEP_CHARS: Final[int] = 200
#: The sentences an ``upkeep`` object carries, every one required.
UPKEEP_KEYS: Final[tuple[str, ...]] = ("means", "when", "how")
#: A helper's file name under the template's ``helpers/``.
_HELPER = re.compile(r"^[a-z][a-z0-9_]{0,40}\.py\Z")
#: What :func:`stale_after_ok` admits, worded for a refusal.
STALE_AFTER_RULE: Final[str] = (
    f"stale_after_s must be 0 (never stale) or a whole number of seconds from "
    f"{CUSTOM_MAX_AGE_MIN_S} to {CUSTOM_MAX_AGE_MAX_S}"
)


def stale_after_ok(value: Any) -> bool:
    """Whether *value* is an agentic field's ``stale_after_s``: ``0`` (never stale) or
    a whole number of seconds in the range a ``custom`` record's ``max_age_s`` takes,
    so both kinds of field age on one scale. ``bool`` is refused though it is an ``int``.
    Shared with the package validator so a template and a package agree."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and (value == 0 or CUSTOM_MAX_AGE_MIN_S <= value <= CUSTOM_MAX_AGE_MAX_S)
    )


@dataclass(frozen=True)
class Upkeep:
    """What an agentic field means, when the crewmate writes it, and how."""

    means: str
    when: str
    how: str
    #: A file under the template's ``helpers/``, or ``None``.
    helper: str | None = None


def _upkeep(name: str, raw: Any, problems: list[str]) -> Upkeep | None:
    """Parse a field's ``upkeep`` object; every problem is appended, never raised."""
    where = f"field {shown(name)}: upkeep"
    if not isinstance(raw, dict):
        problems.append(f"{where} must be an object with {list(UPKEEP_KEYS)}")
        return None
    extra = sorted(str(k) for k in raw if k not in UPKEEP_KEYS and k != "helper")
    if extra:
        problems.append(f"{where}: unknown key(s) {shown_list(extra)}")
    texts: dict[str, str] = {}
    for key in UPKEEP_KEYS:
        value = raw.get(key)
        if not (isinstance(value, str) and value.strip() and len(value) <= MAX_UPKEEP_CHARS):
            problems.append(
                f"{where}.{key} must be a non-empty string of at most {MAX_UPKEEP_CHARS} characters"
            )
        else:
            texts[key] = " ".join(value.split())
    helper = raw.get("helper")
    if "helper" in raw and not (isinstance(helper, str) and _HELPER.match(helper)):
        problems.append(f"{where}.helper must be a file name matching {_HELPER.pattern}")
        helper = None
    if len(texts) != len(UPKEEP_KEYS):
        return None
    return Upkeep(texts["means"], texts["when"], texts["how"], helper)


class ManifestError(ValueError):
    """A manifest or page the loader refuses, with every reason at once."""

    def __init__(self, problems: list[str]) -> None:
        # Kept, logged and sent to the Bot, so a manifest with any number of bad
        # entries still answers with a bounded refusal.
        self.problems = kept_problems(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True, eq=False)
class Shape:
    """The declared shape of an agentic value, one level of it per instance."""

    type: str
    items: Shape | None = None
    properties: Mapping[str, Shape] | None = None
    required: tuple[str, ...] = ()
    values: Shape | None = None
    enum: tuple[Any, ...] = ()

    def describe(self) -> dict[str, Any]:
        """The shape as JSON, in the manifest's own key names."""
        out: dict[str, Any] = {"type": self.type}
        if self.items is not None:
            out["items"] = self.items.describe()
        if self.properties is not None:
            out["properties"] = {k: v.describe() for k, v in self.properties.items()}
        if self.required:
            out["required"] = list(self.required)
        if self.values is not None:
            out["values"] = self.values.describe()
        if self.enum:
            out["enum"] = list(self.enum)
        return out


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str
    fold: str | None
    path: str | None
    agentic: bool
    #: The value's declared shape, or ``None`` when only ``type`` is declared.
    shape: Shape | None = None
    #: What it means and when and how the crewmate writes it, or ``None``.
    upkeep: Upkeep | None = None
    #: How many seconds a written value stays current, ``0`` for never stale, or
    #: ``None`` for the default (``dashboard_agentic.AGENTIC_STALE_AFTER_DEFAULT_S``).
    #: Agentic only; read only while the ``dashboard_stale_fields`` preview is on.
    stale_after_s: int | None = None


def _enum_member_ok(declared: str, value: Any) -> bool:
    if declared == "string":
        return isinstance(value, str)
    if declared == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def _shape(where: str, raw: Mapping[str, Any], problems: list[str], depth: int) -> Shape:
    """Parse the shape keys of *raw*; every problem is appended, never raised."""
    stype = raw.get("type")
    if not isinstance(stype, str) or stype not in FIELD_TYPES:
        problems.append(f"{where}: type {shown(stype)} is not one of {sorted(FIELD_TYPES)}")
        return Shape(type=str(stype))
    if depth > MAX_SHAPE_DEPTH:
        problems.append(f"{where}: shape nests deeper than {MAX_SHAPE_DEPTH} levels")
        return Shape(type=stype)

    def nested(sub: Any, label: str) -> Shape | None:
        if not isinstance(sub, dict):
            problems.append(f"{label}: a shape must be an object")
            return None
        extra = sorted(str(k) for k in sub if k != "type" and k not in SHAPE_KEYS)
        if extra:
            problems.append(f"{label}: unknown shape key(s) {shown_list(extra)}")
        return _shape(label, sub, problems, depth + 1)

    items = properties = values = None
    required: tuple[str, ...] = ()
    enum: tuple[Any, ...] = ()
    if "items" in raw:
        if stype != "array":
            problems.append(f"{where}: items is only for an array")
        else:
            items = nested(raw["items"], f"{where}[]")
    if "properties" in raw or "values" in raw or "required" in raw:
        if stype != "object":
            problems.append(f"{where}: properties, values and required are only for an object")
    if stype == "object" and "properties" in raw and "values" in raw:
        problems.append(f"{where}: properties and values cannot both be declared")
    if stype == "object" and "properties" in raw:
        props = raw["properties"]
        if not isinstance(props, dict) or not props:
            problems.append(f"{where}: properties must be a non-empty object")
        else:
            parsed: dict[str, Shape] = {}
            for key, sub in props.items():
                if not isinstance(key, str) or not _PROPERTY.match(key):
                    problems.append(
                        f"{where}: property {shown(key)} must match {_PROPERTY.pattern}"
                    )
                    continue
                got = nested(sub, f"{where}.{key}")
                if got is not None:
                    parsed[key] = got
            properties = parsed
    if stype == "object" and "values" in raw:
        values = nested(raw["values"], f"{where}[*]")
    if stype == "object" and "required" in raw:
        req = raw["required"]
        if properties is None:
            problems.append(f"{where}: required needs properties")
        elif not isinstance(req, list) or not all(isinstance(r, str) for r in req):
            problems.append(f"{where}: required must be a list of property names")
        else:
            unknown = sorted(set(req) - set(properties))
            if unknown:
                problems.append(
                    f"{where}: required names undeclared properties {shown_list(unknown)}"
                )
            required = tuple(dict.fromkeys(req))
    if "enum" in raw:
        members = raw["enum"]
        if stype not in ("string", "number"):
            problems.append(f"{where}: enum is only for a string or a number")
        elif (
            not isinstance(members, list)
            or not members
            or len(members) > MAX_ENUM
            or not all(_enum_member_ok(stype, m) for m in members)
        ):
            problems.append(f"{where}: enum must list 1 to {MAX_ENUM} {stype} values")
        else:
            enum = tuple(dict.fromkeys(members))
    return Shape(
        type=stype,
        items=items,
        properties=properties,
        required=required,
        values=values,
        enum=enum,
    )


@dataclass(frozen=True)
class TemplateManifest:
    id: str
    version: int
    title: str
    description: str
    source: str
    fields: Mapping[str, FieldSpec]
    #: The first :data:`LEFT_OUT_SAMPLE` fields the manifest declares past
    #: :data:`MAX_FIELDS`, in manifest order. They are not loaded: nothing reads or
    #: writes them, and the page leaves their cells empty. Named so the person and the
    #: agent can see which ones; :attr:`left_out_count` says how many there are in all.
    left_out: tuple[str, ...] = ()
    #: How many fields the manifest declares past :data:`MAX_FIELDS`, exactly.
    left_out_count: int = 0

    @property
    def folds(self) -> frozenset[str]:
        """The crew-log folds this template subscribes to."""
        return frozenset(f.fold for f in self.fields.values() if f.fold)


def _field(name: str, raw: Any, problems: list[str]) -> FieldSpec | None:
    if not _FIELD.match(name):
        problems.append(f"field {shown(name)}: name must match {_FIELD.pattern}")
        return None
    if not isinstance(raw, dict):
        problems.append(f"field {name!r}: spec must be an object")
        return None
    ftype = raw.get("type")
    if not isinstance(ftype, str) or ftype not in FIELD_TYPES:
        problems.append(f"field {name!r}: type {shown(ftype)} is not one of {sorted(FIELD_TYPES)}")
    source = raw.get("source")
    if not isinstance(source, dict):
        problems.append(f"field {name!r}: source must be an object")
        return None
    declares_shape = any(key in raw for key in SHAPE_KEYS)
    if source.get("agentic") is True:
        if set(source) != {"agentic"}:
            problems.append(f"field {name!r}: an agentic source carries no fold or path")
        shape = None
        if declares_shape and isinstance(ftype, str) and ftype in FIELD_TYPES:
            shape = _shape(f"field {name!r}", raw, problems, 1)
        upkeep = _upkeep(name, raw["upkeep"], problems) if "upkeep" in raw else None
        stale_after = None
        if "stale_after_s" in raw:
            stale_after = raw["stale_after_s"]
            if not stale_after_ok(stale_after):
                problems.append(f"field {name!r}: {STALE_AFTER_RULE}")
                stale_after = None
        return FieldSpec(name, str(ftype), None, None, True, shape, upkeep, stale_after)
    if "stale_after_s" in raw:
        problems.append(f"field {name!r}: only an agentic field declares stale_after_s")
    if declares_shape:
        # The fold writes these values, so a shape here would be a promise about
        # bytes nothing on the write path checks.
        problems.append(f"field {name!r}: only an agentic field declares a shape")
    if "upkeep" in raw:
        problems.append(f"field {name!r}: only an agentic field declares upkeep")
    fold, path = source.get("fold"), source.get("path")
    if not isinstance(fold, str) or fold not in FOLD_NAMES:
        problems.append(f"field {name!r}: fold {shown(fold)} is not one of {sorted(FOLD_NAMES)}")
    if not isinstance(path, str) or not _PATH.match(path):
        problems.append(f"field {name!r}: path {shown(path)} must be dotted keys")
    return FieldSpec(name, str(ftype), str(fold), str(path), False)


def _loaded_part(raw: Mapping[str, Any]) -> dict[str, Any]:
    """*raw* with ``fields`` cut to the first :data:`MAX_FIELDS`, the ones loaded."""
    kept = dict(raw)
    if isinstance(raw_fields := raw.get("fields"), dict):
        kept["fields"] = dict(itertools.islice(raw_fields.items(), MAX_FIELDS))
    return kept


def _non_finite_at(raw: Mapping[str, Any]) -> str | None:
    """Where the loaded part of *raw* holds NaN or an infinity, or ``None``.

    Python's ``json`` reads ``NaN`` and ``Infinity`` and writes them back out, so a
    manifest carrying one would make every response that serves it invalid JSON.
    Fields past :data:`MAX_FIELDS` are not walked: they are never loaded or served.
    """
    stack: list[tuple[str, Any]] = [("manifest", _loaded_part(raw))]
    while stack:
        where, value = stack.pop()
        if isinstance(value, float) and not math.isfinite(value):
            return where
        if isinstance(value, Mapping):
            stack.extend(reversed([(f"{where}.{key}", item) for key, item in value.items()]))
        elif isinstance(value, (list, tuple)):
            stack.extend(reversed([(f"{where}[{i}]", item) for i, item in enumerate(value)]))
    return None


def _finite(value: Any) -> Any:
    """*value* with every NaN or infinity replaced by ``None``, so it serializes as JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def wire_manifest(raw: Any) -> Any:
    """The manifest a page is sent: the loaded fields, and only the names of the rest.

    A field past :data:`MAX_FIELDS` is never loaded, so nothing it declares is
    checked; sending its body would put unchecked data in the response. Its name is
    the one thing that leaves, in the same sample and count the loader keeps. A
    stored record is served even when it no longer parses (an ERROR record, a staged
    preview), so a non-finite number is replaced here too rather than trusted to the
    loader.
    """
    if not isinstance(raw, Mapping) or not isinstance(raw_fields := raw.get("fields"), dict):
        return _finite(raw)
    kept = _loaded_part(raw)
    past = [str(name) for name in itertools.islice(raw_fields, MAX_FIELDS, None)]
    if past:
        kept["left_out"] = [name[:NAME_SHOWN] for name in past[:LEFT_OUT_SAMPLE]]
        kept["left_out_count"] = len(past)
    return _finite(kept)


def parse_manifest(raw: Any) -> TemplateManifest:
    """Validate a decoded ``manifest.json``. Refuses with every problem, never a part."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise ManifestError(["manifest must be a JSON object"])
    tid, version, tsource = raw.get("id"), raw.get("version"), raw.get("source")
    if not isinstance(tid, str) or not _ID.match(tid):
        problems.append(f"id {shown(tid)} must match {_ID.pattern}")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        problems.append(f"version {shown(version)} must be a positive integer")
    for key in ("title", "description"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            problems.append(f"{key} must be a non-empty string")
    if not isinstance(tsource, str) or tsource not in SOURCES:
        problems.append(f"source {shown(tsource)} is not one of {sorted(SOURCES)}")
    raw_fields = raw.get("fields")
    fields: dict[str, FieldSpec] = {}
    past: list[str] = []
    if not isinstance(raw_fields, dict) or not raw_fields:
        problems.append("fields must be a non-empty object")
    else:
        # Past the ceiling the card still loads with its first MAX_FIELDS fields:
        # refusing the manifest would take the whole card off the page for one field.
        names = list(raw_fields)
        past = [str(n) for n in names[MAX_FIELDS:]]
        # One problem line however many names are bad, so the refusal stays short.
        bad = [n for n in past if not _FIELD.match(n)]
        if bad:
            more = f" (and {len(bad) - 1} more past the limit)" if len(bad) > 1 else ""
            problems.append(f"field {shown(bad[0])}{more}: name must match {_FIELD.pattern}")
        for name in names[:MAX_FIELDS]:
            spec = raw_fields[name]
            parsed = _field(str(name), spec, problems)
            if parsed is not None:
                fields[parsed.name] = parsed
    if (where := _non_finite_at(raw)) is not None:
        problems.append(f"{shown(where)}: a number must be finite (NaN and Infinity are not JSON)")
    if problems:
        raise ManifestError(problems)
    helpers = sorted(n for n, f in fields.items() if f.upkeep and f.upkeep.helper)
    if helpers and tsource != "builtin":
        raise ManifestError(
            [f"field {n!r}: only a builtin template names an upkeep helper" for n in helpers]
        )
    assert isinstance(tid, str) and isinstance(version, int)  # narrowed by the checks above
    return TemplateManifest(
        id=tid,
        version=version,
        title=raw["title"],
        description=raw["description"],
        source=raw["source"],
        fields=fields,
        left_out=tuple(past[:LEFT_OUT_SAMPLE]),
        left_out_count=len(past),
    )


def _parity_problems(names: set[str], says: str) -> list[str]:
    """One line per name up to :data:`ITEMS_SHOWN`, each cut by :func:`shown`, then a count."""
    ordered = sorted(names)
    lines = [says.format(shown(n)) for n in ordered[:ITEMS_SHOWN]]
    if len(ordered) > ITEMS_SHOWN:
        lines.append(says.format(f"{len(ordered) - ITEMS_SHOWN} more fields"))
    return lines


def check_parity(manifest: TemplateManifest, html: str, left_out: Iterable[str]) -> None:
    """The page binds exactly the manifest's fields, in both directions.

    *left_out* is every name the manifest declares past :data:`MAX_FIELDS`: the page
    may bind one, and its cell stays empty. It is required because the manifest keeps
    only a sample of them; :func:`parse_checked` reads the whole set from the raw
    manifest, and a manifest within the ceiling passes ``()``.
    """
    try:
        bound = html_fields(html)
    except ExtractionRefused as exc:
        raise ManifestError([f"template.html: {exc}"]) from None
    declared = set(manifest.fields)
    problems = _parity_problems(
        bound - declared - set(left_out),
        "template.html binds {}, which the manifest does not declare",
    )
    problems += _parity_problems(
        declared - bound, "manifest declares {}, which template.html never binds"
    )
    if problems:
        raise ManifestError(problems)


def parse_checked(raw: Any, html: str) -> TemplateManifest:
    """:func:`parse_manifest`, then :func:`check_parity` against every declared name.

    The one entry for a caller holding both the raw manifest and its page: the parsed
    manifest names only a sample of the fields past the ceiling, so parity reads the
    full set from *raw* here and nothing keeps it.
    """
    manifest = parse_manifest(raw)
    left_out = list(raw["fields"])[MAX_FIELDS:] if manifest.left_out_count else ()
    check_parity(manifest, html, (str(n) for n in left_out))
    return manifest


def load_template(directory: Path) -> tuple[TemplateManifest, str]:
    """Load and fully check one template directory."""
    try:
        raw = loads_user_json((directory / "manifest.json").read_text(encoding="utf-8"))
        html = (directory / "template.html").read_text(encoding="utf-8")
    # UnicodeDecodeError too, so one non-UTF-8 directory isolates itself: escaping as a
    # bare ValueError would carry past `_scan` and fail the whole registry read.
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError([f"{directory.name}: {exc}"]) from None
    manifest = parse_checked(raw, html)
    missing = [
        f"field {n!r}: upkeep helper helpers/{f.upkeep.helper} is not in {directory.name}"
        for n, f in sorted(manifest.fields.items())
        if f.upkeep and f.upkeep.helper and not (directory / "helpers" / f.upkeep.helper).is_file()
    ]
    if missing:
        raise ManifestError(missing)
    return manifest, html
