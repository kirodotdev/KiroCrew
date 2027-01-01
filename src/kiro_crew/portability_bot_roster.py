"""The roster half of an instance import's per-Bot restore.

Two steps. :func:`merge_roster` runs in a Merge into an install that already has a
``config.json``, right after the named-store merge, and in a Replace that kept that
file over the archive's, right after the replace: it keeps each archive Bot that is
the same Bot as a destination entry (an install merging its own export), adds each
archive Bot whose identity, private memory store and own workspace are all free here,
and names every other one with the reason it was skipped (a write that judges no Bot
skips them all, see :func:`merge_roster`). :func:`imported_bots` then
derives, for each Bot the import installed or kept (by either mode), the DM-thread
slot the later steps need, through the dashboard's own slot rule; a Bot it cannot
resolve gets a roster row ``store_not_owned`` or ``unreadable_record`` instead, and
so does a version-2 Bot whose store on disk is not its own (``store_not_carried``
when the store is not here, else ``store_not_owned``).

The archive config is untrusted input. A value from it reaches a path only after a
check: each agent name and ``member_id`` is a single file name
(``archive_config_vetting.config_document_refusal``, before this module sees the
config), which the up-front crewmate and user-level agent scans rely on when they
look up files at a Bot's name; a store or workspace name is joined to a folder only
after :func:`_candidate_reason` validates it. An added ``agents`` entry carries only
fields that validate as
``KiroCrewAgentConfig`` fields of their declared type (:func:`merged_entry`), an
added ``memory_stores`` entry only ``MemoryStoreConfig`` ones
(:func:`merged_store_entry`), and the roster write is add-only: three new keys per Bot (its ``agents`` entry, its
``memory_stores`` entry and its ``workspaces`` entry), never a change to a key the
destination already has beyond what :func:`update_config_locked` does to every
``config.json`` it writes (it stamps ``meta``, and drops retired section keys and
stale shared channel agents).
"""

from __future__ import annotations

import copy
import functools
import logging
import math
import os
import typing
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.portability_bot_types import (
    LOAD_CONFIG,
    ImportedBot,
    PartOutcome,
    is_reserved_bot_name,
    raw_entry_identity,
    raw_entry_slug,
)

logger = logging.getLogger(__name__)


#: The only archive ``agents`` fields an added entry carries; every other field takes
#: the destination's default, as for a Bot a create path makes. ``kiro_agent`` is set.
_COPIED_FIELDS: frozenset[str] = frozenset(
    {
        "member_id",
        "workspace",
        "memory_store",
        "display_name",
        "description",
        "triggers",
        "starters",
        "starred",
        "star_order",
        "session_color",
        "avatar",
        "imported",
        "max_workers",
        "approval_mode",
    }
)


@dataclass(frozen=True)
class RosterMerge:
    """What :func:`merge_roster` did: the Bot names it added or kept, and one row per skip.

    ``kept`` names each archive Bot that is the same Bot as a destination entry
    (:func:`same_bot`) when the mutation judged the Bots; its destination entry is left
    as it is. When it judged none (:func:`merge_roster`'s last paragraph), ``kept`` and
    ``added`` are empty and every archive Bot has a skip row. ``held`` names each
    archive Bot for whose name the up-front scan gave an answer
    (``portability_bot_crewmates.crewmate_name_held``): a file the import did not write
    holds that name, or the scan could not be made. It is the scan's result as it
    stands, whatever became of the Bot, so it is set the same way when the mutation
    judged no Bot, and it is empty when the archive names no Bot. A skip row carries
    the scan's answer as its reason when no roster check gave a reason first, and
    ``foreign_owner`` before any of them.
    """

    added: list[str] = field(default_factory=list)
    skipped: list[PartOutcome] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    held: frozenset[str] = frozenset()


def _skip(name: str, reason: str) -> PartOutcome:
    return PartOutcome(bot=name, part="roster", status="skipped", reason=reason)


def _section(data: dict, key: str) -> dict | None:
    """The raw ``data[key]`` table: ``{}`` when absent or null, ``None`` for any other non-object."""
    value = data.get(key)
    if value is None:
        return {}
    return value if isinstance(value, dict) else None


def _same_lock(a: Path, b: Path) -> bool:
    """Whether config files *a* and *b* are serialized by one sidecar lock.

    The sidecar is ``<name>.lock`` beside the file (``_config_write_lock``), so the two
    share it when they have the same name in the same directory, compared as the file
    system sees the directory: a path spelled through a link still matches. ``False``
    when a directory cannot be read; the two are then locked as two files.
    """
    try:
        return os.path.normcase(a.name) == os.path.normcase(b.name) and os.path.samefile(
            a.parent, b.parent
        )
    except OSError:
        return False


def _existing_slug(name: str, entry: Any) -> str | None:
    """:func:`raw_entry_slug` of a destination agent, ``None`` when it has no valid one."""
    try:
        return raw_entry_slug(name, entry)
    except (ValueError, TypeError):
        return None


def same_bot(name: str, entry: Any, destination_agents: Mapping[str, Any]) -> bool:
    """Whether archive Bot *name* is the same Bot as the destination's entry of that name.

    True when the destination has an entry under exactly *name* and both entries have
    the same identity (:func:`raw_entry_identity`): the same ``member_id`` and the same
    ``memory_store``. A version-1 Bot has an empty ``member_id`` on both sides. That is
    what an install merging its own export finds; any other name match is a different
    Bot that only shares the name.
    """
    if name not in destination_agents:
        return False
    identity = raw_entry_identity(entry)
    return identity is not None and identity == raw_entry_identity(destination_agents[name])


@functools.lru_cache(maxsize=1)
def _agent_field_types() -> dict[str, Any]:
    from kiro_crew.config.sections_session import KiroCrewAgentConfig

    return dict(typing.get_type_hints(KiroCrewAgentConfig))


def _field_value_ok(kind: Any, value: Any) -> bool:
    if kind is bool:
        return isinstance(value, bool)
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind is float:
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
    if kind in (str, dict):
        return isinstance(value, kind)
    if typing.get_origin(kind) is list and typing.get_args(kind) == (str,):
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return False


@functools.lru_cache(maxsize=1)
def _store_field_types() -> dict[str, Any]:
    from kiro_crew.config.memory_sections import MemoryStoreConfig

    return dict(typing.get_type_hints(MemoryStoreConfig))


def merged_store_entry(name: str, member_id: str, entry: Any) -> dict | None:
    """The ``memory_stores`` entry a Merge adds for archive Bot *name*, or ``None``.

    Validated as :func:`merged_entry` validates the agent entry: ``owner_member`` is
    the Bot's name, whatever the archive says; ``owner_member_id`` must equal
    *member_id* and ``memory_version`` must be the integer 2; every other
    ``MemoryStoreConfig`` field must hold a value of its declared type, else the entry
    is rejected. A key the schema does not model is not copied.
    """
    if not isinstance(entry, dict):
        return None
    if entry.get("owner_member_id") != member_id or not member_id:
        return None
    version = entry.get("memory_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 2:
        return None
    types = _store_field_types()
    out: dict[str, Any] = {}
    for key, value in entry.items():
        if key == "owner_member" or key not in types:
            continue
        if not _field_value_ok(types[key], value):
            return None
        out[key] = copy.deepcopy(value)
    out["owner_member"] = name
    return out


def merged_entry(name: str, entry: Any) -> dict | None:
    """The ``agents`` entry a Merge adds for archive Bot *name*, or ``None`` when it is rejected.

    What a create path sets for a Bot that runs as its own agent: ``kiro_agent`` is
    the Bot's own name (its own crewmate file), whatever the archive says. Only
    the fields in ``_COPIED_FIELDS`` are copied, so every other field takes this
    install's default and a key the schema does not model (one main retired, say) is
    ignored, as the loader never reads it; a copied value must be of its field's declared type (``bool``
    is no ``int``; a ``float`` is finite; a ``list[str]`` holds only ``str``), else
    the whole entry is rejected. ``approval_mode`` never rejects the entry and is never
    widened. A ``max_workers`` of 0 or less is left out. ``starters``
    keeps only what a save keeps (``member_starters.clean_starters``, which leaves out
    a credential-shaped starter).
    """
    from kiro_crew.config.sections_agent_fields import (
        MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE,
        MEMBER_APPROVAL_MODES,
    )
    from kiro_crew.member_starters import clean_starters

    if not isinstance(entry, dict):
        return None
    types = _agent_field_types()
    out: dict[str, Any] = {}
    for key, value in entry.items():
        if key not in _COPIED_FIELDS or key not in types:
            continue
        if key == "approval_mode":
            # Never widened: unset opens the Bot's thread in trust, so only a value
            # other than that is carried, and an unknown one is carried as normal.
            if value not in ("", MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE):
                out[key] = value if value in MEMBER_APPROVAL_MODES else MEMBER_APPROVAL_MODES[0]
            continue
        if not _field_value_ok(types[key], value):
            return None
        if key == "max_workers" and value <= 0:
            continue
        if key == "starters":
            out[key] = clean_starters(value).kept
            continue
        out[key] = copy.deepcopy(value)
    out["kiro_agent"] = name
    return out


def _candidate_reason(
    name: str,
    entry: Any,
    archive_stores: Mapping[str, Any],
    stores_added: Collection[str],
    stores_root: Path,
    doc: dict,
) -> str:
    """Why the archive Bot *name* cannot be added to *doc*, or ``""`` when it can.

    *doc* is the destination config as read under the config lock, including every
    Bot this same mutation already added, so two archive Bots that collide with each
    other are decided as if the first had been there all along.
    """
    from kiro_crew.member_workspace import DEFAULT_WORKSPACE
    from kiro_crew.members import (
        MemberSlugError,
        is_dispatchable_member_name,
        is_valid_member_name,
        validate_slug,
    )
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, memory_store_name_defect
    from kiro_crew.validation import WORKSPACE_NAME_RE

    if not (
        isinstance(entry, dict) and is_valid_member_name(name) and is_dispatchable_member_name(name)
    ):
        return "config_rejected"
    member_id = entry.get("member_id")
    if member_id in (None, ""):
        return "no_member_id"
    if not isinstance(member_id, str):
        return "config_rejected"
    try:
        slug = validate_slug(member_id)
    except MemberSlugError:
        return "config_rejected"
    store = entry.get("memory_store")
    if (
        not isinstance(store, str)
        or store == DEFAULT_MEMORY_STORE
        or memory_store_name_defect(store) is not None
    ):
        return "config_rejected"
    if merged_store_entry(name, member_id, archive_stores.get(store)) is None:
        return "config_rejected"
    workspace = entry.get("workspace")
    if not isinstance(workspace, str) or not workspace:
        return "config_rejected"
    if workspace != DEFAULT_WORKSPACE and not WORKSPACE_NAME_RE.fullmatch(workspace):
        return "config_rejected"
    if merged_entry(name, entry) is None:
        return "config_rejected"

    agents = doc["agents"]
    folded = name.casefold()
    if any(isinstance(n, str) and (n == name or n.casefold() == folded) for n in agents):
        return "name_taken"
    if any(_existing_slug(n, e) == slug for n, e in agents.items()):
        return "slug_taken"
    if any(isinstance(e, dict) and e.get("member_id") == member_id for e in agents.values()) or any(
        isinstance(s, dict) and s.get("owner_member_id") == member_id
        for s in doc["memory_stores"].values()
    ):
        return "member_id_taken"
    if store not in stores_added:
        # A store this import did not put here: either one of this install's (kept),
        # or the archive never carried it.
        return "store_taken" if os.path.lexists(stores_root / store) else "store_not_carried"
    if store in doc["memory_stores"] or any(
        isinstance(e, dict) and e.get("memory_store") == store for e in agents.values()
    ):
        return "store_taken"
    if workspace == DEFAULT_WORKSPACE or workspace in doc["workspaces"]:
        return "workspace_taken"
    return ""


def merge_roster(
    archive_config: Mapping[str, Any],
    mc: Path,
    *,
    stores_added: Collection[str],
    teams_installed: bool = False,
) -> RosterMerge:
    """Decide every archive Bot's roster outcome in ONE locked config write.

    *archive_config* is the archive's effective config
    (``portability_bots.archive_effective_config``); *mc* the data
    home; *stores_added* the names of the stores THIS import put under
    ``mc / memory_stores`` (a Merge's named-store merge created them, a Replace
    installed them in place of this install's). The reserved ``default`` agent is never a
    Bot and is not considered. An archive Bot that is the same Bot as the destination
    entry of its name (:func:`same_bot`) is ``kept`` when the mutation judges it (see
    the last paragraph): nothing is written for it, and the import goes on as for a Bot
    it brought. Any other Bot is added only when its name (exact
    and case-folded), its slug, its non-empty ``member_id``, its non-default memory
    store (config entry, and the directory is one *stores_added* names) and its
    non-default workspace name are all free here, and no file the import did not
    write would run it: a Bot whose name has a crewmate file the owner record gives
    another data home is skipped first, with ``foreign_owner``, and one whose name
    has a user-level agent file or another crewmate file that is not this data
    home's is skipped (``portability_bot_crewmates.crewmate_name_held``).
    ``RosterMerge.held`` names every Bot that scan answered for, whatever became of
    the Bot. Those
    scans run once per name, before the config lock is taken; every config condition
    is checked against the document as read under
    the config lock, so a concurrent create wins and the archive Bot is skipped. That
    document is the judged view: for each of ``agents``, ``memory_stores`` and
    ``workspaces``, the ``config.json`` section with the ``config.local.json`` section
    merged over it, read under the overlay's own write lock,
    which the mutation takes after the config lock and holds until ``config.json`` is
    renamed into place. An overlay that resolves to the file the config lock covers
    (a ``config.local.json`` linked to ``config.json``) shares that lock
    (:func:`_same_lock`): no second lock is taken, since it would wait on this
    thread's own, and the overlay is the document read under the config lock.
    The overlay is never written; every entry the mutation adds
    goes to ``config.json`` and into the view. A Bot whose workspace directory under the
    data home holds anything is skipped with ``workspace_taken``: a folder with files is
    never adopted, and an empty one is free, as for a create path. So is one whose
    directory ``publish_member_workspace`` finds named by a workspace of either config
    file. One whose store has no member database naming it is skipped
    ``store_not_owned``.
    For each Bot that passed every check, the mutation adds a
    ``workspaces`` entry naming a fresh directory under the data home (the archive's
    own ``dir`` is never used: it is a path the archive chose) and then, right
    before the Bot is written, runs ``crew_teams.release_for_create`` as every create
    path does, so the new Bot starts on no team; ``TeamsUnavailable`` withdraws the
    workspace entry and skips that Bot with ``write_failed``. With *teams_installed*
    (this import installed the archive's ``crew-teams`` document) that step is not
    run, and an added Bot is on each team that document lists its name on. That
    document is another step's and lists names, so it can also name a Bot this
    install keeps. For the Bot that passed, the mutation then adds
    its ``agents`` entry (cut back by :func:`merged_entry`) and its ``memory_stores``
    entry (owned by its ``member_id``, cut back by :func:`merged_store_entry`). Nothing
    is deleted: an empty workspace directory made for a Bot that was not added stays.

    A destination entry is never replaced: an archive Bot whose name is taken by
    another Bot is skipped whatever that Bot looks like. Its reason is
    ``foreign_owner`` when the up-front scan found the crewmate file at that name on
    record for another data home (checked first; a user-level agent of the name makes
    the scan answer ``user_agent_named`` instead), else :func:`_candidate_reason`'s
    first reason: ``name_taken``, unless the entry does not validate
    (``config_rejected``) or has no ``member_id`` (``no_member_id``, checked before its
    store, workspace and other fields). When the mutation judges no Bot (the last
    paragraph), it is skipped ``write_failed`` or ``config_rejected`` instead. In every
    case this function writes nothing for the destination Bot (no entry, no store
    entry, no team membership). An installed ``crew-teams`` document that lists the
    destination Bot's name puts that Bot on the team, and that write is another
    step's.

    Never raises: a refused write skips every Bot it would have added. Three cases
    judge no Bot. Then none is kept or added and every archive Bot is skipped (even one
    that is the same Bot as an entry here): :func:`update_config_locked` raises before the
    mutation runs (the lock cannot be taken, for one), with ``write_failed`` for an
    ``OSError``, else ``config_rejected``; or the mutation finds no ``config.json`` (a
    symlink counts, even a dangling one), or an ``agents``, ``memory_stores`` or
    ``workspaces`` value of either file neither an object nor null, with
    ``config_rejected``; or the overlay's lock cannot be taken (``write_failed``) or a
    ``config.local.json`` that is there cannot be read as an object
    (``config_rejected``): a name it may hold cannot be ruled out. An absent overlay,
    or an absent or null section, reads as empty.
    """
    import contextlib

    from kiro_crew import crew_teams
    from kiro_crew.config.loader import (
        ConfigReadError,
        _config_write_lock,
        _invalidate_config_cache,
        _lock_target,
        read_config_for_update,
        update_config_locked,
    )
    from kiro_crew.config.paths import config_dir
    from kiro_crew.config.resolution import _deep_merge
    from kiro_crew.config.sections_session import WorkspaceConfig
    from kiro_crew.member_workspace import (
        MemberWorkspaceUnavailable,
        _holds_anything,
        publish_member_workspace,
        workspace_dir_name,
    )
    from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
    from kiro_crew.portability_bot_crewmates import crewmate_name_held

    raw_agents = archive_config.get("agents")
    raw_stores = archive_config.get("memory_stores")
    archive_agents: dict = raw_agents if isinstance(raw_agents, dict) else {}
    archive_stores: dict = raw_stores if isinstance(raw_stores, dict) else {}
    if not archive_agents:
        return RosterMerge()
    added_set = frozenset(s for s in stores_added if isinstance(s, str))
    target = mc / "config.json"
    overlay_path = _lock_target(mc / "config.local.json")
    # An overlay that resolves to the file the config lock covers (a hand-made
    # ``config.local.json`` link to ``config.json``) shares its sidecar lock. The
    # mutation already runs under that lock, and a second one on it would wait on
    # this thread's own until the lock times out.
    one_lock = _same_lock(overlay_path, _lock_target(target))
    stores_root = mc / MEMORY_STORES_DIR_NAME
    names = [n for n in archive_agents if isinstance(n, str) and not is_reserved_bot_name(n)]
    # The user-agent and crewmate-file scans, once per name, before the config lock.
    # The user-agent scan reads the spec pins of this install's config view, never
    # the live config through the loader, whose write-back would rewrite config.json.
    pins = _destination_pins()
    scan = functools.partial(crewmate_name_held, pins=pins)
    held = {name: _held_reason(scan, name) for name in names}
    added: list[str] = []
    kept: list[str] = []
    skipped: dict[str, PartOutcome] = {}
    # What the mutation wrote per added Bot, to tell after a raised
    # write whether it landed: (agents entry, store name, store entry, workspace).
    wrote: dict[str, tuple[dict, str, dict, str]] = {}
    # The overlay lock, entered from inside the mutation, is released when this stack
    # closes, after update_config_locked has renamed config.json into place.
    locks = contextlib.ExitStack()
    # The overlay document, or the reason every Bot is skipped; read once.
    overlay: list[dict | str] = []

    def refuse(reason: str) -> None:
        for name in names:
            skipped[name] = _skip(name, reason)

    def mutate(data: dict) -> dict | None:
        added.clear()
        kept.clear()
        skipped.clear()
        wrote.clear()
        keys = ("agents", "memory_stores", "workspaces")
        sections = {key: _section(data, key) for key in keys}
        if not os.path.lexists(target) or any(v is None for v in sections.values()):
            refuse("config_rejected")
            return None
        if not overlay:
            # Base lock first, overlay lock second; held until the stack closes.
            try:
                if one_lock:
                    # One file under one lock, held already: the overlay is the
                    # document read under it. A copy, since entries are added to *data*.
                    overlay.append(copy.deepcopy(data))
                else:
                    locks.enter_context(_config_write_lock(overlay_path))
                    overlay.append(read_config_for_update(overlay_path))
            except ConfigReadError:
                overlay.append("config_rejected")
            except OSError:
                overlay.append("write_failed")
        if isinstance(overlay[0], str):
            refuse(overlay[0])
            return None
        over = {key: _section(overlay[0], key) for key in keys}
        if any(v is None for v in over.values()):
            refuse("config_rejected")
            return None
        # Written: the config.json sections. Judged: the view, each base section with
        # the overlay's merged over it; it gets each added entry too.
        doc: dict[str, dict] = {k: v for k, v in sections.items() if v is not None}
        view = {k: _deep_merge(doc[k], over[k] or {}) for k in keys}
        for name in names:
            entry = archive_agents[name]
            if same_bot(name, entry, view["agents"]):
                kept.append(name)
                continue
            try:
                reason = (
                    "foreign_owner"
                    if held[name] == "foreign_owner"
                    else _candidate_reason(
                        name, entry, archive_stores, added_set, stores_root, view
                    )
                    or held[name]
                )
            except Exception:  # noqa: BLE001 - archive-authored; refuses this one Bot
                logger.warning("import: archive Bot %r could not be judged", name, exc_info=True)
                reason = "config_rejected"
            if reason:
                skipped[name] = _skip(name, reason)
                continue
            store = entry["memory_store"]
            workspace = entry["workspace"]
            # A folder here that holds anything is never adopted as an added Bot's
            # workspace: its files would become that Bot's. An empty one is free.
            if _holds_anything(config_dir() / workspace_dir_name(workspace)):
                skipped[name] = _skip(name, "workspace_taken")
                continue
            # The one file read, after every cheaper check: the database must name
            # this Bot, as the reader requires.
            if not _database_names(stores_root / store, entry["member_id"], store):
                skipped[name] = _skip(name, "store_not_owned")
                continue
            try:
                # Re-checks the name against this document, and the directory against
                # every workspace value of config.json and of the view, and makes the
                # directory; a collision refuses this one Bot.
                publish_member_workspace(
                    data,
                    workspace,
                    WorkspaceConfig(dir=workspace_dir_name(workspace)),
                    also_declared=[*doc["workspaces"].values(), *view["workspaces"].values()],
                )
            except MemberWorkspaceUnavailable:
                skipped[name] = _skip(name, "workspace_taken")
                continue
            if not teams_installed:
                try:
                    # Inside the config lock, after every check for this Bot passed
                    # and right before its name is registered (the contract of
                    # crew_teams.release_name).
                    crew_teams.release_for_create(name)
                except crew_teams.TeamsUnavailable:
                    data["workspaces"].pop(workspace, None)
                    skipped[name] = _skip(name, "write_failed")
                    continue
            doc["workspaces"] = data["workspaces"]
            view["workspaces"][workspace] = data["workspaces"][workspace]
            store_entry = merged_store_entry(name, entry["member_id"], archive_stores[store])
            agent_entry = merged_entry(name, entry)
            doc["memory_stores"][store] = view["memory_stores"][store] = store_entry
            doc["agents"][name] = view["agents"][name] = agent_entry
            if agent_entry is not None and store_entry is not None:
                wrote[name] = (
                    copy.deepcopy(agent_entry),
                    store,
                    copy.deepcopy(store_entry),
                    workspace,
                )
            added.append(name)
        if not added:
            return None
        for key, value in doc.items():
            data[key] = value
        return data

    try:
        with locks:
            update_config_locked(target, mutate=mutate)
    except Exception as exc:  # the import has already installed stores; report, never abort
        logger.warning("import: the roster merge raised: %s", exc, exc_info=True)
        reason = "write_failed" if isinstance(exc, OSError) else "config_rejected"
        # The write can raise after the document landed (a later step of the
        # locked update failed), so the config is read again: a Bot whose entries
        # are there as this mutation wrote them is added.
        landed = _landed(mc, wrote)
        # A kept Bot needed no write: the destination entry the decision read is
        # still there.
        for name in names:
            if name in landed:
                continue
            if name in added or (name not in skipped and name not in kept):
                skipped[name] = _skip(name, reason)
        added[:] = [name for name in added if name in landed]
    if added:
        _invalidate_config_cache()
    ordered = [skipped[n] for n in names if n in skipped]
    return RosterMerge(
        added=list(added),
        skipped=ordered,
        kept=list(kept),
        held=frozenset(name for name in names if held[name]),
    )


def _destination_pins() -> dict[str, str]:
    """The spec pins of this install's config view (``portability_bots._installed_config``).

    ``{}`` when it cannot be read: no pin applies, the fail-closed reading.
    """
    from kiro_crew import portability_bots

    try:
        config = portability_bots._installed_config()
    except Exception:  # noqa: BLE001 - no pins is the fail-closed reading
        logger.warning("import: this install's config could not be read", exc_info=True)
        return {}
    return portability_bots.spec_pins_of(config)


def _held_reason(scan: Any, name: str) -> str:
    """``scan(name)`` (the crewmate-name pre-scan); ``config_rejected`` when it raises."""
    try:
        return str(scan(name))
    except Exception:  # noqa: BLE001 - refuses this one Bot, never the others
        logger.warning("import: the crewmate file of %r could not be checked", name, exc_info=True)
        return "config_rejected"


def _landed(mc: Path, wrote: Mapping[str, tuple[dict, str, dict, str]]) -> frozenset[str]:
    """The Bots of *wrote* whose entries ``mc / config.json`` holds exactly as written.

    Read as a document after a roster write raised. A Bot counts as landed only when
    its ``agents`` entry and its ``memory_stores`` entry are equal to what the
    mutation wrote and its ``workspaces`` entry is there. Empty when the config
    cannot be read: then no Bot is reported added.
    """
    from kiro_crew.portability_bot_export import read_config_document

    if not wrote:
        return frozenset()
    try:
        doc = read_config_document(str(mc))
    except Exception:  # noqa: BLE001 - unread: nothing is known to have landed
        logger.warning("import: the config could not be read again", exc_info=True)
        return frozenset()
    if not isinstance(doc, Mapping):
        return frozenset()
    agents, stores, workspaces = (doc.get(k) for k in ("agents", "memory_stores", "workspaces"))
    if not (
        isinstance(agents, Mapping)
        and isinstance(stores, Mapping)
        and isinstance(workspaces, Mapping)
    ):
        return frozenset()
    return frozenset(
        name
        for name, (agent, store, store_entry, workspace) in wrote.items()
        if agents.get(name) == agent
        and stores.get(store) == store_entry
        and workspace in workspaces
    )


def _database_names(directory: Path, member_id: str, store: str) -> bool:
    """Whether the member database in *directory* names *member_id* and *store*.

    It decides whether an import adopts that store, so it asks for the full check.
    """
    from kiro_crew.memory_stores import MEMORY_DB_FILE
    from kiro_crew.vector_memory import read_member_database_identity, sqlite3

    try:
        identity = read_member_database_identity(directory / MEMORY_DB_FILE, full=True)
        return identity == (member_id, store)
    except (OSError, ValueError, sqlite3.Error):
        return False


def imported_bots(
    mc: Path, names: Iterable[str], *, config: Any = LOAD_CONFIG
) -> tuple[list[ImportedBot], list[PartOutcome]]:
    """Each Bot of *names* as the destination config holds it after the import, with its DM slot.

    *mc* is the data home the import wrote. *config* is its loaded config, which the
    import reads once after its mode branch; ``None`` says it could not be read
    (every Bot is ``unreadable_record``), and the default reads the import's config
    view (``portability_bots._installed_config``: the document without the loader's
    write-back, the cache dropped first, so the import's own write is seen).
    The slot key and its memory generation come from the dashboard's own rule,
    ``members_thread._member_thread_slot``, so the import derives exactly the key an
    open of the thread would. A Bot whose store does not resolve as its own
    (``UnknownMemoryStore`` or ``ValueError`` from that rule) is reported with reason
    ``store_not_owned``; any other failure for one Bot with ``unreadable_record``.
    That rule checks the declarations only, so a version-2 Bot (one with a
    ``member_id``) must also pass the reader's own check on disk,
    ``memory_stores.require_member_memory_store``: the store directory, and in it a
    member database that names this Bot. One that fails it is reported
    ``store_not_carried`` when no entry is at the store's path under
    ``memory_stores/``, else ``store_not_owned``. A version-1 Bot has no database
    identity and is not checked. The second list holds only those rows. Never raises.
    """
    bots: list[ImportedBot] = []
    outcomes: list[PartOutcome] = []
    wanted = [n for n in names if isinstance(n, str)]
    try:
        from kiro_crew import members as members_mod
        from kiro_crew import portability_bots
        from kiro_crew.config.paths import config_dir
        from kiro_crew.dashboard.handlers.members import _member_thread_slot
        from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME, require_member_memory_store

        if Path(os.path.realpath(mc)) != Path(os.path.realpath(config_dir())):
            raise ValueError(f"{mc} is not this process's data home")
        if config is None:
            raise ValueError("the installed config could not be read")
        if config is LOAD_CONFIG:
            config = portability_bots._installed_config()
        cfg = config
    except Exception:
        logger.warning("import: the installed roster could not be read", exc_info=True)
        return [], [PartOutcome(n, "roster", "skipped", "unreadable_record") for n in wanted]

    for name in wanted:
        try:
            agent = cfg.agents.get(name)
            if agent is None:
                raise LookupError(f"Bot {name!r} is not in the installed roster")
            member_id = agent.member_id
            store = agent.memory_store
            if not isinstance(member_id, str) or not isinstance(store, str):
                raise TypeError("member identity or memory binding is not a string")
            slug = members_mod.member_slug(name, cfg)
        except Exception:
            logger.warning("import: Bot %r could not be read", name, exc_info=True)
            outcomes.append(PartOutcome(name, "roster", "skipped", "unreadable_record"))
            continue
        try:
            slot_key, generation = _member_thread_slot(cfg, name, slug)
        except ValueError:  # UnknownMemoryStore included
            outcomes.append(PartOutcome(name, "roster", "skipped", "store_not_owned"))
            continue
        except Exception:
            logger.warning("import: Bot %r has no derivable DM slot", name, exc_info=True)
            outcomes.append(PartOutcome(name, "roster", "skipped", "unreadable_record"))
            continue
        if member_id:
            # The slot rule checks the declarations only. A version-2 Bot is imported
            # only when its store also passes the reader's own check on disk: the
            # store directory, and in it a member database that names this Bot.
            try:
                require_member_memory_store(cfg, name)
            except ValueError:  # UnknownMemoryStore included
                carried = os.path.lexists(mc / MEMORY_STORES_DIR_NAME / store)
                reason = "store_not_owned" if carried else "store_not_carried"
                outcomes.append(PartOutcome(name, "roster", "skipped", reason))
                continue
            except Exception:
                logger.warning("import: Bot %r's store could not be checked", name, exc_info=True)
                outcomes.append(PartOutcome(name, "roster", "skipped", "unreadable_record"))
                continue
        bots.append(
            ImportedBot(
                name=name,
                slug=slug,
                member_id=member_id,
                memory_store=store,
                generation=generation,
                slot_key=slot_key,
                kiro_agent=agent.kiro_agent,
            )
        )
    return bots, outcomes
