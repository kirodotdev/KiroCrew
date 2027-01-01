"""What a whole-install export carries for each roster Bot, and what it records it did not.

A Bot is more than its config entry: its dashboard record lives under
``members/<slug>/dashboard/``, the package that dashboard carries (its record's pin,
or for a record that runs its template the one its newest retained versions pin,
``portability_bot_types.carried_pin``) lives under ``artifacts/<package>/``, and it
may have a briefing and a claimed welcome. This
module enumerates exactly those files for :func:`portability_stream._build_export_zip`
and :func:`portability_stream._measure_nonsession_footprint`, through the same pinned,
no-follow walk the other trees use (``portability._walk_contained``).

The archive carries a pinned package under ``bot-artifacts/<package>/``
(:data:`BOT_ARTIFACTS_DIR`), never under ``artifacts/``: ``artifacts`` is a snapshot
component, and an importer that does not know Bot stores clears and refills a
component tree the archive carries on Replace, which would erase every other
artifact on its install. For the same reason a Bot's folder files go under
``bot-members/<slug>/`` (:data:`BOT_MEMBERS_DIR`), never under ``members/``, which is
a whole-tree snapshot component too.

What it never enumerates: ``member-records/`` (DM bindings, rules and goals),
``crew-panels/`` (the gateway-owned page snapshots) and anything under the Kiro home
(crewmate files). The import regenerates bindings, page snapshots and minimal
crewmate files from the config and the carried artifact instead of trusting archive
bytes for them. For rules, goals and crewmate files that carried abilities, the
manifest records only that they existed (names, never contents), so the import can
tell the person what did not travel.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import retry_read_sharing_window
from kiro_crew.members import MEMBERS_DIR_NAME
from kiro_crew.portability_bot_types import (
    BOT_ARTIFACTS_DIR,
    BOT_MEMBERS_DIR,
    CARRIED_MEMBER_SINGLE_FILES,
    DECLARATIONS_NOT_CARRIED,
    LINKED_CONFIG,
    MAX_CREWMATE_FILE_BYTES,
    MAX_RECORD_BYTES,
    MEMBER_STORES_NOT_CARRIED,
    UNSTAGED_ARTIFACT_FILES,
    BoundedReadError,
    carried_member_file,
    carried_pin,
    crewmate_file_state,
    declared_identities,
    is_reserved_bot_name,
    raw_entry_slug,
    read_fd_at_most,
    safe_path_component,
    version_file_number,
)
from kiro_crew.user_json import strip_utf8_bom

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_LISTED_BOTS",
    "MAX_CONFIG_BYTES",
    "MAX_CREWMATE_FILE_BYTES",
    "ExportBots",
    "bot_manifest_fields",
    "crewmate_files_customised",
    "export_bots",
    "iter_bot_store_files",
    "linked_members_fields",
    "load_roster",
    "member_records_not_carried",
    "read_config_document",
    "read_effective_document",
    "roster",
    "user_agent_fields",
]

#: At most this many slugs (or names) a manifest list carries; the rest is a count.
MAX_LISTED_BOTS = 500

#: A ``config.json`` larger than this yields no roster (and so no Bot stores).
MAX_CONFIG_BYTES = 16 * 1024 * 1024

ARTIFACTS_DIR = "artifacts"

#: The record kinds an export names per Bot without carrying them.
RECORD_KINDS: tuple[str, ...] = ("member-rules", "member-goals")


def _agents_and_slug(config: Any) -> tuple[Any, Any]:
    """The ``agents`` table of *config* and the slug rule that reads it.

    A loaded config goes through ``members.member_slug``. A raw config
    document (what the export reads, so it never runs the loader's write-back or its
    publishes) uses the same rule on the entry itself: the stored ``member_id`` as a
    validated slug, else the slug derived from the name.
    """
    from kiro_crew.members import member_slug

    if isinstance(config, Mapping):
        agents = config.get("agents")

        def _raw_slug(name: str, _config: Any) -> str:
            return raw_entry_slug(name, agents.get(name) if isinstance(agents, Mapping) else None)

        return agents, _raw_slug
    return getattr(config, "agents", None), member_slug


def roster(config: Any) -> list[tuple[str, str]]:
    """``(name, slug)`` for every Bot of the config ``agents`` table, in config order.

    *config* is a loaded config or a raw config document
    (:func:`read_effective_document`); ``slug`` is ``members.member_slug(name, config)``
    either way. The reserved ``default`` agent is not a Bot and is never listed. An
    entry whose slug cannot be
    derived (a ``member_id`` that is not a valid slug) is left out: it has no member
    directory an export could name. A second entry deriving an already-listed slug is
    left out too, so no store is carried twice.
    """
    from kiro_crew.members import MemberSlugError

    agents, slug_of = _agents_and_slug(config)
    if not isinstance(agents, Mapping):
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in agents:
        if not isinstance(name, str) or not name or is_reserved_bot_name(name):
            continue
        try:
            slug = slug_of(name, config)
        except (MemberSlugError, ValueError):
            continue
        if slug in seen:
            continue
        seen.add(slug)
        out.append((name, slug))
    return out


def read_config_document(mc_real: str, leaf: str = "config.json") -> Mapping[str, Any] | None:
    """``<mc_real>/<leaf>`` as a JSON object; ``None`` when absent or unreadable.

    Read as a document through a no-follow open, bounded at
    :data:`MAX_CONFIG_BYTES`, never through the config loader, so the read neither
    rewrites ``config.json`` nor publishes settings. The bytes are parsed as the loader
    parses them: read as UTF-8 text, one leading byte-order mark dropped, then
    ``json.loads`` on the text's UTF-8 bytes. On Windows a ``PermissionError`` from the
    open is retried through :func:`~kiro_crew.atomic_write.retry_read_sharing_window`,
    the helper the loader's own read goes through.
    """
    path = os.path.join(mc_real, leaf)
    try:
        fd = retry_read_sharing_window(
            lambda: platform_compat.open_file_no_reparse(path, nonblocking=True), path
        )
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = _read_fd_bounded(fd, MAX_CONFIG_BYTES)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    if raw is None:
        logger.warning("%s over %d bytes, read as absent", leaf, MAX_CONFIG_BYTES)
        return None
    try:
        # The loader's own steps (``read_config_text``, then ``json.loads`` on bytes).
        text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").read()
        doc = json.loads(strip_utf8_bom(text).encode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        logger.warning("%s unreadable, read as absent", leaf)
        return None
    return doc if isinstance(doc, Mapping) else None


def read_effective_document(mc_real: str) -> Mapping[str, Any] | None:
    """``config.json`` with ``config.local.json`` merged over it, as the loader merges them.

    With no ``config.json`` entry the overlay is merged over an empty document, as the
    loader runs it; ``None`` when a ``config.json`` is there and reads as ``None``
    (:func:`read_config_document`): the loader may read it. An overlay that is absent or does not read as an object adds nothing, as the
    loader ignores it. A linked overlay is resolved once (``os.path.realpath``) and
    its target read the same way, as the loader reads through it.
    """
    from kiro_crew.config.resolution import _deep_merge

    doc = read_config_document(mc_real)
    if doc is None and os.path.lexists(os.path.join(mc_real, "config.json")):
        return None
    local = os.path.realpath(os.path.join(mc_real, "config.local.json"))
    overlay = read_config_document(os.path.dirname(local), os.path.basename(local))
    return _deep_merge(dict(doc or {}), dict(overlay)) if overlay is not None else doc


def load_roster(mc_real: str) -> list[tuple[str, str]]:
    """:func:`roster` of this install's config document (:func:`read_effective_document`).

    Empty when the document cannot be read: an export never fails because the roster
    is unreadable; it then carries no Bot stores, exactly as an install with no Bots.
    """
    doc = read_effective_document(mc_real)
    return roster(doc) if doc is not None else []


def _valid_slug(slug: object) -> bool:
    """The artifact store's own slug rule, so a pinned package names one directory."""
    from kiro_crew.artifacts import slug_is_well_formed

    return isinstance(slug, str) and slug_is_well_formed(slug)


def _read_fd_bounded(fd: int, limit: int) -> bytes | None:
    """:func:`read_fd_at_most` from the start of *fd*, rewound after; ``None`` when it fails.

    Raises ``OSError`` only from the rewind, which the callers answer as unreadable.
    """
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        return read_fd_at_most(fd, limit)
    except BoundedReadError:
        return None
    finally:
        os.lseek(fd, 0, os.SEEK_SET)


def _read_record_doc(fd: int) -> Mapping[str, Any] | None:
    """The JSON object a dashboard record or version file behind *fd* holds, or ``None``.

    Read up to ``portability_bot_types.MAX_RECORD_BYTES``, the cap the import reads
    the staged record and version files with, and rewound, so the caller archives the
    same bytes.
    """
    try:
        raw = _read_fd_bounded(fd, MAX_RECORD_BYTES)
    except OSError:
        return None
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return doc if isinstance(doc, Mapping) else None


def _newest_version_names(names: Sequence[str]) -> set[str]:
    """The ``instance.MAX_RETAINED_VERSIONS`` newest ``<n>.json`` names of *names*.

    Chosen by name (``portability_bot_types.version_file_number``: ASCII digits with
    no leading zero), in ``instance._prune_versions``'s order (by ``(n, name)``), before
    any file is parsed, so a file that does not parse still takes its place: the import
    chooses the same set from the same names.
    """
    from kiro_crew.dashboard_templates.instance import MAX_RETAINED_VERSIONS

    found = sorted((n, name) for name in names if (n := version_file_number(name)) is not None)
    return {name for _n, name in found[-MAX_RETAINED_VERSIONS:]}


def _hold_if_newest(held: dict[str, int], unheld: set[str], name: str, fd: int) -> None:
    """Keep a duplicate of *fd* in *held* while *name* is among the newest version names.

    *held* maps a version name to a descriptor duplicated from the walked one, and
    never holds more than ``instance.MAX_RETAINED_VERSIONS``: a name that falls out of
    :func:`_newest_version_names` has its duplicate closed. So the newest files are
    parsed after the walk, from the same open files the export archived, and no other
    is. A duplicate that cannot be made leaves that name unparsed and adds it to
    *unheld*, so the caller knows the newest set it parses may be incomplete.
    """
    if version_file_number(name) is None:
        return
    try:
        held[name] = os.dup(fd)
    except OSError:
        unheld.add(name)
        return
    keep = _newest_version_names(list(held))
    for dropped in [n for n in held if n not in keep]:
        os.close(held.pop(dropped))


def _held_versions(held: Mapping[str, int], chosen: set[str]) -> dict[int, Mapping[str, Any]]:
    """The documents of the *chosen* version files *held* has open, by ``n``.

    Each read (bounded) with :func:`_read_record_doc`; one that does not parse is
    left out. Only what the carried pin reads is kept.
    """
    versions: dict[int, Mapping[str, Any]] = {}
    for name in sorted(chosen):
        n = version_file_number(name)
        if n is None or name not in held:
            continue
        doc = _read_record_doc(held[name])
        if doc is not None:
            versions[n] = {"package": doc["package"]} if "package" in doc else {}
    return versions


def _live_binding_is(mc_real: str, package: str, binding: str) -> bool:
    """Whether *package*'s live version on the source is a carriable package bound to *binding*.

    The record's raw ``meta.json`` document must first pass the import's whole
    staged-gate metadata rule, by the gate's own function
    ``portability_bot_stores.admitted_package_meta`` called on that document (it
    decodes, names *package*, holds each ``REFUSED_META_FIELDS`` key only as the
    store's own empty value and decodes with it empty, and is
    ``dashboard_package.DASHBOARD_KIND`` in ``kind`` and every ``version_kinds``
    value). That rule holds every case in which ``scan_bound_dashboards`` names no
    binding (a record of another kind, which the scan does not list; a live pointer,
    ``ArtifactStore._is_live_pointer``) and the ones the scan binds but the gate
    refuses (a retained version of another kind, a copy with provenance, a forged
    empty value or slug), so a package this check passes is never one the import
    refuses for its metadata (a record that pins its own package carries it
    unchecked, :func:`_carried_package`, and the import judges it). The gate's file
    rules (every version file bound, ``current.html``
    equal to the highest version, no extra files, the pinned page) are the import's
    alone, so a package carried here can still be refused for its files, which the
    import reports (``older_pages_not_restored``). A record that passes is bound to
    ``dashboard_package.live_binding_of`` of its stored current content, as the scan
    reads it. The scan's ``dashboard_package.MAX_BINDING_SCAN`` cap is no rule of a
    binding: past it the scan reports itself incomplete, never a different binding.

    The record is read once by ``artifacts.read_stored_record``, the store's read that
    writes nothing (an export never writes the source: no ``artifacts/`` is created and
    a record with no event log is not backfilled), bounded by ``MAX_RECORD_BYTES``,
    the cap the gate reads the staged ``meta.json`` with, and refusing a link at
    ``meta.json``; the one document it returns is what the rule judges and decodes.
    Anything it cannot read (``artifacts.STORED_READ_FAILURES``) is no.
    """
    from pathlib import Path

    from kiro_crew.artifact_store import dashboard_package
    from kiro_crew.artifacts import STORED_READ_FAILURES, read_stored_record
    from kiro_crew.portability_bot_stores import admitted_package_meta

    try:
        stored = read_stored_record(
            Path(mc_real) / ARTIFACTS_DIR, package, max_meta_bytes=MAX_RECORD_BYTES
        )
    except STORED_READ_FAILURES:
        return False
    if admitted_package_meta(stored.document, stored.meta_path, package) is None:
        return False
    try:
        return dashboard_package.live_binding_of(stored.content) == binding
    except STORED_READ_FAILURES:
        return False


def _carried_package(
    mc_real: str,
    slug: str,
    record: Mapping[str, Any] | None,
    versions: Mapping[int, Mapping[str, Any]] | None,
) -> str:
    """The package slug the export carries for Bot *slug*, or ``""``.

    The carried pin (``portability_bot_types.carried_pin``) of the record and its newest
    retained versions. When the record pins a package that is the one, whatever its
    live binding (the import judges it). *versions* is ``None`` when one of the newest
    version files could not be held (:func:`_hold_if_newest`): the import parses every
    archived version file, so a pin chosen from the rest could name a package it never
    uses, and a record that runs its template then carries none. When the record runs
    its template the package its versions pin is carried only while its live version
    is bound to ``crewmate:<slug>`` on the source and its metadata passes the import's
    gate (:func:`_live_binding_is`): a package since rebound to another Bot is that
    Bot's to carry, and one the import would refuse for its metadata is not carried.
    """
    from kiro_crew.dashboard_templates.instance import _package_field

    pin = carried_pin(record if record is not None else {}, versions or {})
    if pin is None or not _valid_slug(pin[0]):
        return ""
    if record is not None and _package_field(record)[0]:
        return pin[0]
    if versions is None:
        return ""
    return pin[0] if _live_binding_is(mc_real, pin[0], f"crewmate:{slug}") else ""


def _keep_member_file(rel: PurePath) -> bool:
    """The walk filter for ``members/<slug>/``: the carried allowlist, then the export's own."""
    from kiro_crew import portability as _pf

    return carried_member_file(rel.parts[2:]) and _pf._keep_for_export(rel)


def _keep_package_file(rel: PurePath) -> bool:
    """The walk filter for ``artifacts/<P>/``: the export's own, minus the unstaged files.

    A file the import never stages (:data:`UNSTAGED_ARTIFACT_FILES`: the comment
    thread) is not carried, so it does not leave this install in an archive that
    cannot restore it. One filter serves the zip writer and the size measured before
    it, since both walk :func:`iter_bot_store_files`.
    """
    from kiro_crew import portability as _pf

    return rel.parts[2:] not in UNSTAGED_ARTIFACT_FILES and _pf._keep_for_export(rel)


def _open_member_file(mc_real: str, rel: PurePath) -> int | None:
    """A descriptor for the one export file *rel*, or ``None`` when it is not carried.

    Opened through ``portability._open_contained_file`` (every ancestor pinned, the
    leaf not followed and containment-checked, as the walk opens a file) and
    duplicated, so the caller owns and closes it as with ``_walk_contained``.
    """
    from kiro_crew import portability as _pf

    if not _keep_member_file(rel):
        return None
    with _pf._open_contained_file(mc_real, rel) as fd:
        return None if fd is None else os.dup(fd)


def _member_store_files(mc_real: str, slug: str) -> Iterator[tuple[PurePath, int]]:
    """``members/<slug>/``'s carried files: the record's own, its versions, the single files.

    Only ``dashboard/`` and ``dashboard/versions/`` are entered; the rest of the
    member folder (host state, Bot-written history) is never listed.
    """
    from kiro_crew import portability as _pf

    member = PurePath(MEMBERS_DIR_NAME, slug)
    for parts in CARRIED_MEMBER_SINGLE_FILES:
        fd = _open_member_file(mc_real, member.joinpath(*parts))
        if fd is not None:
            yield member.joinpath(*parts), fd
    yield from _pf._walk_contained(mc_real, member / "dashboard" / "versions", _keep_member_file)


def iter_bot_store_files(
    mc_real: str, bots: Sequence[tuple[str, str]]
) -> Iterator[tuple[PurePath, int]]:
    """Yield ``(arcrel, fd)`` for every Bot store file a whole-install export carries.

    For each ``(name, slug)`` of *bots*: the files under ``members/<slug>/`` that
    ``carried_member_file`` admits (:func:`_member_store_files`: the record's files
    opened by name, ``dashboard/versions/`` walked, ``briefing.md`` and
    ``welcome_claimed.json`` opened by name), then every regular file under
    ``artifacts/<P>/`` that ``portability._keep_for_export`` admits and the import
    stages (:func:`_keep_package_file`: not the comment thread), where ``P`` is
    the package that Bot carries (:func:`_carried_package`: the record's pin, or for a
    record that runs its template the package its newest retained versions pin while it
    is still this Bot's). *arcrel* is the archive
    path: a member file is renamed to ``bot-members/<slug>/...``
    (:data:`BOT_MEMBERS_DIR`), a package file to ``bot-artifacts/<P>/...``
    (:data:`BOT_ARTIFACTS_DIR`). Every open pins the
    ancestors and refuses a link (``portability._walk_contained`` and
    ``_open_contained_file``), so a linked ``members/<slug>`` or ``artifacts/<P>`` is
    refused rather than followed and every descriptor is containment-checked against
    *mc_real*. A package two Bots pin is carried once.

    The caller closes each descriptor, as with ``_walk_contained``. ``instance.json``
    is read (bounded) before it is yielded and its descriptor rewound. Of the walked
    ``versions/<n>.json`` files only the ``instance.MAX_RETAINED_VERSIONS`` newest names
    (:func:`_newest_version_names`, chosen by name before any is parsed) are read, once
    the walk is done, from descriptors duplicated off the ones yielded
    (:func:`_hold_if_newest`), so the caller archives the same bytes the package was
    chosen from and no other version file is parsed. One of those newest files whose
    descriptor cannot be duplicated makes a record that runs its template carry no
    package (:func:`_carried_package`). Every carried file is archived whether or not
    it parses.
    """
    from kiro_crew import portability as _pf
    from kiro_crew.members import MemberSlugError, validate_slug

    carried_packages: set[str] = set()
    for _name, slug in bots:
        try:
            validate_slug(slug)
        except (MemberSlugError, ValueError):
            continue
        record: Mapping[str, Any] | None = None
        walked: list[str] = []
        held: dict[str, int] = {}
        unheld: set[str] = set()
        try:
            for rel, fd in _member_store_files(mc_real, slug):
                if rel.parts[2:] == ("dashboard", "instance.json"):
                    record = _read_record_doc(fd)
                elif rel.parts[2:4] == ("dashboard", "versions") and len(rel.parts) == 5:
                    walked.append(rel.name)
                    _hold_if_newest(held, unheld, rel.name, fd)
                yield PurePath(BOT_MEMBERS_DIR, *rel.parts[1:]), fd
            newest = _newest_version_names(walked)
            versions = None if unheld & newest else _held_versions(held, newest)
        finally:
            for fd in held.values():
                os.close(fd)
        package = _carried_package(mc_real, slug, record, versions)
        if not package or package in carried_packages:
            continue
        carried_packages.add(package)
        for rel, fd in _pf._walk_contained(
            mc_real, PurePath(ARTIFACTS_DIR, package), _keep_package_file
        ):
            yield PurePath(BOT_ARTIFACTS_DIR, *rel.parts[1:]), fd


def _capped(items: list[Any]) -> tuple[list[Any], int]:
    return items[:MAX_LISTED_BOTS], max(0, len(items) - MAX_LISTED_BOTS)


def _record_names(directory: str) -> set[str]:
    """The entry names in one record-kind directory; empty when it is not a directory."""
    try:
        with os.scandir(directory) as scan:
            return {e.name for e in scan if not e.is_dir(follow_symlinks=False)}
    except OSError:
        return set()


def member_records_not_carried(
    bots: Sequence[tuple[str, str]],
) -> tuple[dict[str, list[str]], int]:
    """Which roster Bots have a rules or goals record this export does not carry.

    ``({slug: [kind, ...]}, more)``: for each kind of :data:`RECORD_KINDS`, whether
    ``member-records/<kind>/<slug>.json`` exists, decided from a directory listing only;
    no record is opened. At most :data:`MAX_LISTED_BOTS` slugs in sorted order, with
    *more* counting the rest.
    """
    from kiro_crew.member_records import records_root

    root = str(records_root())
    listings = {kind: _record_names(os.path.join(root, kind)) for kind in RECORD_KINDS}
    found: dict[str, list[str]] = {}
    for slug in sorted({slug for _name, slug in bots}):
        kinds = [kind for kind in RECORD_KINDS if f"{slug}.json" in listings[kind]]
        if kinds:
            found[slug] = kinds
    keys, more = _capped(sorted(found))
    return {k: found[k] for k in keys}, more


def crewmate_files_customised(bots: Sequence[tuple[str, str]]) -> tuple[list[str], int]:
    """Roster Bot names whose crewmate file carries more than the minimal shape.

    ``(names, more)``: each name whose ``mate_config.mate_config_path(name)`` is not
    exactly the file ``write_mate_config`` writes, or cannot be read (a link, not a
    regular file, over :data:`MAX_CREWMATE_FILE_BYTES`, not JSON). An absent file is
    not listed. A name that could not be a crewmate file name (a path separator, a
    NUL or a leading dot) is never opened. At most :data:`MAX_LISTED_BOTS` names in
    sorted order, with *more* counting the rest.
    """
    names = sorted(
        {
            name
            for name, _slug in bots
            if safe_path_component(name) and crewmate_file_state(name) == "customised"
        }
    )
    return _capped(names)


def bot_manifest_fields(bots: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """The top-level manifest keys a whole-install export adds for its Bots.

    ``bot_stores`` marks an archive that carries Bot stores; the two lists name what
    it does not carry, each with a ``_more`` count only when the list was capped.
    ``contents.bot_store_files`` is written by the caller, which counts the files.
    :func:`export_bots` adds :func:`user_agent_fields`, which reads the config document.
    """
    records, records_more = member_records_not_carried(bots)
    customised, customised_more = crewmate_files_customised(bots)
    fields: dict[str, Any] = {
        "bot_stores": 1,
        "member_records_not_carried": records,
        "crewmate_files_customised": customised,
    }
    if records_more:
        fields["member_records_not_carried_more"] = records_more
    if customised_more:
        fields["crewmate_files_customised_more"] = customised_more
    return fields


def user_agent_fields(doc: Mapping[str, Any] | None) -> dict[str, Any]:
    """The manifest key naming the config's agents that run on a user-level agent file.

    ``bots_on_user_agents``: every name of the document's ``agents`` table that is not
    reserved and could be a file name, for which ``mate_config.user_agent_named`` holds
    with the pins the loader would keep (``agent_spec_pins.coerce_spec_pins`` of
    ``agent.spec_pins``), so the config loader is never called. At most
    :data:`MAX_LISTED_BOTS` names in sorted order, with ``bots_on_user_agents_more``
    only when capped. ``{}`` (no key) when *doc* is ``None``, has no ``agents`` table, or
    the user agents folder cannot be scanned: an archive without the key proves nothing.
    """
    from kiro_crew import agent_spec_pins, mate_config

    agents = doc.get("agents") if doc is not None else None
    if not isinstance(agents, Mapping):
        return {}
    agent_section = doc.get("agent") if doc is not None else None
    raw_pins = agent_section.get("spec_pins") if isinstance(agent_section, Mapping) else None
    try:
        pins = agent_spec_pins.coerce_spec_pins(raw_pins)
        names = sorted(
            name
            for name in agents
            if isinstance(name, str)
            and not is_reserved_bot_name(name)
            and safe_path_component(name)
            and mate_config.user_agent_named(name, pins=pins)
        )
    except Exception:  # noqa: BLE001 - a scan that fails proves nothing; the export goes on
        logger.warning("Could not list the agents on a user-level agent file", exc_info=True)
        return {}
    listed, more = _capped(names)
    fields: dict[str, Any] = {"bots_on_user_agents": listed}
    if more:
        fields["bots_on_user_agents_more"] = more
    return fields


#: The two settings files that declare Bots, in the order the loader merges them.
_SETTINGS_FILES: tuple[str, ...] = ("config.json", "config.local.json")


def _declared(mc_real: str, *, follow: bool) -> dict[str, tuple[str, str]]:
    """The Bots the two settings files of *mc_real* declare, by identity.

    ``declared_identities`` of ``config.json`` with ``config.local.json`` merged over
    it, as the loader merges them. A file that is a link is read through its resolved
    target when *follow*, as :func:`read_effective_document` reads a linked overlay,
    and is left out when not. So ``follow=False`` gives the settings as the archive
    carries them, and ``follow=True`` the ones the loader runs. Each file is read by
    :func:`read_config_document`; one it does not give as an object adds nothing.
    """
    from kiro_crew.config.resolution import _deep_merge

    merged: dict[str, Any] = {}
    for leaf in _SETTINGS_FILES:
        path = os.path.join(mc_real, leaf)
        if os.path.islink(path):
            if not follow:
                continue
            path = os.path.realpath(path)
        doc = read_config_document(os.path.dirname(path), os.path.basename(path))
        if doc is not None:
            merged = _deep_merge(merged, dict(doc))
    return declared_identities(merged)


def declarations_not_carried(mc_real: str) -> list[str]:
    """The Bots the source runs whose declaration the archived settings do not carry.

    ``[]`` unless a settings file is a link, so no other install pays a second read.
    Else the sorted names that the followed settings declare (:func:`_declared`) and
    that the settings as archived do not declare with the same identity.
    """
    if not any(os.path.islink(os.path.join(mc_real, leaf)) for leaf in _SETTINGS_FILES):
        return []
    ran = _declared(mc_real, follow=True)
    carried = _declared(mc_real, follow=False)
    return sorted(name for name, identity in ran.items() if carried.get(name) != identity)


def linked_members_fields(mc_real: str) -> dict[str, Any]:
    """The manifest key of an export that carries no Bot's member stores, with the reason.

    ``members`` may be a link or a junction: ``member_folder._open_folder`` follows one
    on purpose (``snapshot_components._LINKABLE_TREE_ROOTS``). An export never does,
    since the archive would ship whatever the link names: every open pins its
    ancestors (:func:`iter_bot_store_files`), so no record, briefing or pinned package
    below such a root is found and none is carried. ``bot_member_stores_not_carried``
    (:data:`MEMBER_STORES_NOT_CARRIED`) says so, with the reason word the snapshot
    records for the same root (``snapshot.SKIP_LINKED_TREE_ROOT``); without it
    the import would read an archive that holds no store of a Bot as a Bot that had
    none. ``{}`` when ``members`` is a real directory or is not there.
    """
    from kiro_crew.snapshot import SKIP_LINKED_TREE_ROOT

    if not platform_compat.is_link_or_junction(os.path.join(mc_real, MEMBERS_DIR_NAME)):
        return {}
    return {MEMBER_STORES_NOT_CARRIED: SKIP_LINKED_TREE_ROOT}


@dataclass(frozen=True)
class ExportBots:
    """One export's Bots, read once: the roster and the manifest keys it adds.

    ``roster`` is what :func:`iter_bot_store_files` walks; ``fields`` is
    :func:`bot_manifest_fields` of that same roster with :func:`user_agent_fields` of
    the document it came from, and :func:`linked_members_fields` when it has a Bot.
    When a settings file is a link, ``fields`` also names what the archived settings
    leave out (:func:`export_bots`).
    """

    roster: tuple[tuple[str, str], ...] = ()
    fields: Mapping[str, Any] = field(default_factory=dict)


def export_bots(mc_real: str) -> ExportBots:
    """Build the roster and the Bot manifest fields from one :func:`read_effective_document`.

    The export writes and measures the archive from this one value, so the Bot stores
    it carries and the manifest that describes them come from the same read.

    An export never follows a settings file that is a link into the archive, and the
    loader does read through one. So with a linked ``config.json`` or
    ``config.local.json`` the fields gain ``bot_declarations_not_carried``
    (:func:`declarations_not_carried`, capped as every list here, with its ``_more``
    count). When ``config.json`` itself is the link, the roster read gives no Bot and
    no Bot's stores are walked: if the settings the loader runs declare a Bot, the
    fields then say so with ``bot_member_stores_not_carried`` and the reason word
    ``linked_config``, as a linked ``members`` root does.
    """
    doc = read_effective_document(mc_real)
    bots = roster(doc) if doc is not None else []
    fields = {**bot_manifest_fields(bots), **user_agent_fields(doc)}
    if bots:
        fields.update(linked_members_fields(mc_real))
    left_out, more = _capped(declarations_not_carried(mc_real))
    if left_out:
        fields[DECLARATIONS_NOT_CARRIED] = left_out
        if more:
            fields[f"{DECLARATIONS_NOT_CARRIED}_more"] = more
    if (
        doc is None
        and os.path.islink(os.path.join(mc_real, "config.json"))
        and _declared(mc_real, follow=True)
    ):
        # Without the key the import would read an archive that holds no store of a
        # Bot as a Bot that had none.
        fields[MEMBER_STORES_NOT_CARRIED] = LINKED_CONFIG
    return ExportBots(roster=tuple(bots), fields=fields)
