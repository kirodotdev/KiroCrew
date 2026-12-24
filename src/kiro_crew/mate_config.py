"""Crewmate-owned agent config -- the eager copy of RFC *mate-owned-agent-config*.

The file is a custom-agent JSON in the ``~/.kiro/agents/`` format, kept in the
Crew-owned ``~/.kiro/mates/agents/<id>.json`` (:func:`kiro_crew.config.paths.mate_agents_dir`,
named by :func:`mate_config_path`), which resolution reads and the agent picker
does not. It is written EAGERLY at creation (RFC §5.4): the source agent copied
once, its prompt inlined so no ``file://`` link survives, written atomically at
``0o600``. A stamp, not a parent.
Crewmate data (``member_id``, workspace, store, avatar, model) stays on the
``agents.<name>`` binding in ``config.json``.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Literal, overload

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.atomic_write import (
    atomic_write,
    discard_replacement,
    rename_with_retry,
    stage_replacement,
    text_bytes,
)
from kiro_crew.config import paths as paths_mod
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.user_json import copy_json_document

logger = logging.getLogger(__name__)


class MateConfigError(Exception):
    """A crewmate config file could not be written from its source agent."""


def _refuse_unsafe_name(mate_id: str) -> None:
    """Refuse *mate_id* when it is not exactly one path component.

    The id is joined into ``mates/agents/<id>.json``, and missing folders are created,
    so a name such as ``../x`` or ``a/b`` would write outside that folder.
    """
    from kiro_crew.members import is_single_path_component

    if not is_single_path_component(mate_id):
        raise MateConfigError(
            f"{str(mate_id)[:40]!r} is not a single path component, so no Bot may own a "
            "file by that name; rename the Bot"
        )


class ForeignMateFileError(MateConfigError):
    """The crewmate file at that name is one another instance sharing the Kiro home wrote."""


class OwnerRecordFull(MateConfigError):
    """The owner record a writer built is over ``MAX_OWNERS_BYTES``; it is not stored."""


def _refuse_service_name(mate_id: str) -> None:
    """Refuse *mate_id* when it names the mate conductor or worker spec.

    Both are generated into the same folder as the crewmates' own files
    (``agent_files.MATE_SERVICE_AGENT_FILENAMES``), so a crewmate by either name
    would overwrite one of them.
    """
    from kiro_crew.agent_files import is_mate_service_agent

    if is_mate_service_agent(mate_id):
        raise MateConfigError(
            f"{mate_id!r} is the name of a spec Kiro Crew generates, so no Bot may "
            "own a file by that name; rename the Bot"
        )


def user_agent_named(name: str, *, pins: Mapping[str, str] | None = None) -> bool:
    """Whether a user-level agent declares *name*. Blocking.

    A crewmate's own file is published under its name only when no user-level
    agent declares it (``publish_mate_agents``, ``mate_worker.mate_file_for_member``),
    so a crewmate of that name would be bound to someone's custom agent instead of
    its copy. Every create path refuses the name. *pins* are the spec pins a
    declared name resolves with (``agent_specs.agent_spec_absent``); ``None`` reads
    the live config's, and an import passes its own config view's.
    """
    from kiro_crew.agent_sdk import agent_specs

    if not name:
        return False
    agents_dir = paths_mod.kiro_agents_dir()
    # Without pins the call keeps the two-argument shape every other caller uses.
    if pins is None:
        return not agent_specs.agent_spec_absent(agents_dir, name)
    return not agent_specs.agent_spec_absent(agents_dir, name, pins)


#: Why a create naming another template is refused (:func:`start_template_refusal`).
MATE_TEMPLATE_UNSUPPORTED = (
    "Bots start from the built-in worker; create it, then add abilities from that "
    "agent in its editor."
)


def start_template_refusal(kiro_agent: str, key: str) -> str:
    """The refusal for creating crew *key* from template *kiro_agent*, else ``""``.

    :func:`adopt_own_file` writes the source-free worker file and reads no
    template, so a template's tools, restrictions, servers, skills and prompt
    would not reach the crewmate. A create may therefore name only the built-in
    template (``DEFAULT_CREWMATE_TEMPLATE``) or *key* itself, the crew's config
    key, which :func:`adopt_own_file` leaves bound to that template. Both create
    doors (``POST /api/agents``, ``kirocrew agent create``) ask this before
    writing anything.
    """
    from kiro_crew.change_card_catalog_kinds import DEFAULT_CREWMATE_TEMPLATE

    if kiro_agent in (DEFAULT_CREWMATE_TEMPLATE, key):
        return ""
    return MATE_TEMPLATE_UNSUPPORTED


#: The mark a Bot file's name carries when its id would name a Windows device.
_DEVICE_ESCAPE = "_"


def _names_a_device(name: str) -> bool:
    """Whether Windows reads a file named *name* (any extension) as a device."""
    return name.split(".", 1)[0].rstrip(" ").casefold() in WINDOWS_DEVICE_STEMS


def mate_config_path_in(folder: Path, mate_id: str) -> Path:
    """:func:`mate_config_path` with the Bot folder *folder*."""
    if not _names_a_device(mate_id.lstrip(_DEVICE_ESCAPE)):
        return folder / f"{mate_id}.json"
    if not mate_id.startswith(_DEVICE_ESCAPE):
        bare = folder / f"{mate_id}.json"
        if bare.is_file():
            return bare
    return folder / f"{_DEVICE_ESCAPE}{mate_id}.json"


def mate_config_path(mate_id: str) -> Path:
    """The crewmate's own custom-agent file, existing or not.

    ``mates/agents/<id>.json``, except when the id, less any leading ``_``,
    starts with a Windows device name (``CON``, ``NUL``, ``COM1`` ... before the
    first dot, any case; ``constants.WINDOWS_DEVICE_STEMS``). Windows opens the
    device for such a name in every folder, so the file takes one more leading
    ``_``: ``Nul`` is ``_Nul.json`` and ``_nul`` is ``__nul.json``. The rule is
    the same on every platform, so a Bot folder copied between machines keeps
    working, and no two ids share a file. A file an earlier build wrote under
    the bare device name (off Windows only) keeps that name while it exists.
    :func:`mate_id_of_file` maps a file name back to its id.
    """
    return mate_config_path_in(paths_mod.mate_agents_dir(), mate_id)


def mate_id_of_file(path: Path) -> str:
    """The id of the Bot whose own file *path* is, by its name; ``""`` when none.

    The inverse of :func:`mate_config_path`, for a reader that lists the Bot
    folder. ``""`` for an escaped name while a bare file an earlier build wrote
    still holds its id. Any other name is its own stem.
    """
    stem = path.stem
    if not stem.startswith(_DEVICE_ESCAPE) or not _names_a_device(stem.lstrip(_DEVICE_ESCAPE)):
        return stem
    mate_id = stem[len(_DEVICE_ESCAPE) :]
    return mate_id if mate_config_path_in(path.parent, mate_id).stem == stem else ""


def has_mate_config(mate_id: str) -> bool:
    """Whether *mate_id* has a crewmate config file in ``mates/agents/``.

    Never for the mate conductor or worker, whose generated specs share that folder.
    """
    from kiro_crew.agent_files import is_mate_service_agent

    return not is_mate_service_agent(mate_id) and mate_config_path(mate_id).is_file()


def crewmate_file_on_record(mate_id: str) -> bool:
    """Whether THIS instance ever wrote a crewmate file *mate_id* (``owners.json``).

    Every crewmate file write records its id with the writer's data home and
    nothing removes it, so this still answers True after the file is deleted.
    An entry another instance sharing the Kiro home wrote is not this one's.

    A file with no entry at all was written before the record existed. It is
    this instance's when this instance's roster names it (the ``config.agents[mate_id]``
    crewmate binding points at the file by name), and it is recorded then, once,
    under the owner lock, so another instance sharing the Kiro home finds this
    one's entry afterwards. Otherwise it stays unowned and answers False.
    Raises :class:`MateConfigError` when the record exists but cannot be read.
    """
    owner = _read_owners().get(mate_id)
    if owner is not None:
        return owner == _this_home()
    if not mate_config_path(mate_id).is_file() or not _on_this_roster(mate_id):
        return False
    return _record_unowned_file(mate_id)


def _on_this_roster(mate_id: str) -> bool:
    """Whether this instance's ``config.json`` binds a crewmate that owns file *mate_id*.

    A crewmate file is named by its binding's alias, and the binding points at it
    by that same name (``mate_worker._claimed_file``): ``agents[mate_id]`` has a
    ``member_id`` and ``kiro_agent == mate_id``. An unreadable config answers
    False: the file then stays unowned, as before.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        config = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable config claims nothing
        logger.warning("config unreadable; Bot file %r stays unowned", mate_id, exc_info=True)
        return False
    binding = config.agents.get(mate_id)
    return bool(getattr(binding, "member_id", "")) and getattr(binding, "kiro_agent", "") == mate_id


def _record_unowned_file(mate_id: str) -> bool:
    """Record *mate_id* as this instance's, unless another instance recorded it first.

    Re-reads the record under the owner lock, the lock :func:`write_mate_spec`
    holds, so two instances asking at once agree on one owner. A failed write
    answers False, and so does a record that would pass its size limit
    (:class:`OwnerRecordFull`, raised before the write): the file stays unowned this
    pass and is asked about again.
    """
    try:
        with _owners_lock():
            owners = _read_owners()
            owner = owners.get(mate_id)
            if owner is not None:
                return owner == _this_home()
            owners[mate_id] = _this_home()
            atomic_write(_owners_path(), _owners_bytes(owners), mode=0o600)
    except (OSError, OwnerRecordFull) as exc:
        logger.warning("could not record Bot file %r as this instance's: %s", mate_id, exc)
        return False
    logger.info(
        "recorded Bot file %r, which predates the owner record, as this instance's", mate_id
    )
    return True


def crewmate_file_recorded_here(mate_id: str) -> bool:
    """Whether the owner record already names THIS data home as *mate_id*'s writer.

    A pure read: unlike :func:`crewmate_file_on_record` it never records an unowned
    file, so an import that has just installed a roster naming *mate_id* does not
    adopt a file another Bot left at that name. Raises :class:`MateConfigError` when
    the record exists but cannot be read.
    """
    return _read_owners().get(mate_id) == _this_home()


def crewmate_file_foreign(mate_id: str) -> bool:
    """Whether the owner record names ANOTHER data home as the writer of *mate_id*'s file.

    Such a file is never this instance's to keep or adopt: :func:`write_mate_spec`
    refuses it (:class:`ForeignMateFileError`). Raises :class:`MateConfigError` when the
    record exists but cannot be read.
    """
    owner = _read_owners().get(mate_id)
    return bool(owner) and owner != _this_home()


def source_agents_dir(source_agent: str) -> Path:
    """The folder *source_agent*'s spec is read from: the user level, except for
    the mate conductor and worker, which Crew generates into ``mates/agents/``."""
    from kiro_crew.agent_files import is_mate_service_agent

    if is_mate_service_agent(source_agent):
        return paths_mod.mate_agents_dir()
    return paths_mod.kiro_agents_dir()


def _resolved_source_spec(source_agent: str) -> dict[str, Any]:
    """Read *source_agent*'s user-level spec with ``prompt`` inlined as literal text.

    Read once through ``agent_specs.load_agent_spec``; a ``file://`` prompt becomes
    literal text and a prompt-less one the KAS fallback, so the copy projects as
    the source does. The mate service specs are read from the crewmate folder
    (:func:`source_agents_dir`).
    """
    agents_dir = source_agents_dir(source_agent)
    try:
        spec = agent_specs.load_agent_spec(agents_dir, source_agent)
    except agent_specs.AgentSpecUnreadable as exc:
        raise MateConfigError(
            f"source agent {source_agent!r} has no readable spec to copy: {exc}"
        ) from exc
    # A deep copy the caller owns: load_agent_spec already deep-copies, but the
    # resolve + reassign below mutates, so never risk touching a memoised parse.
    spec = copy_json_document(spec)
    try:
        prompt = agent_specs.resolve_prompt(spec, agent_id=source_agent, agents_dir=agents_dir)
    except agent_specs.AgentSpecUnreadable as exc:
        raise MateConfigError(
            f"source agent {source_agent!r} prompt could not be inlined: {exc}"
        ) from exc
    spec["prompt"] = prompt
    return spec


def minimal_mate_spec(mate_id: str) -> dict[str, Any]:
    """The RFC §5.4 minimal crewmate file for *mate_id*: its identity and empty additions.

    The one definition of that shape: :func:`write_mate_config` writes it, and the
    instance import compares a crewmate file against it to tell whether the owner
    added abilities the archive does not carry.
    """
    return {
        # Identity: the file declares the id it resolves under (declared-name-wins),
        # so the crewmate file resolves under the crewmate.
        "name": mate_id,
        "prompt": "",
        "mcpServers": {},
        "tools": [],
        "allowedTools": [],
        "skills": [],
        "resources": [],
    }


def mate_spec_text(spec: dict[str, Any]) -> str:
    """The text a crewmate file holding *spec* is written as (:func:`write_mate_spec`)."""
    return json.dumps(spec, indent=2)


@overload
def write_mate_config(
    mate_id: str, *, only_if_absent: Literal[False] = ..., unbound: bool = ...
) -> Path: ...


@overload
def write_mate_config(
    mate_id: str, *, only_if_absent: bool, unbound: bool = ...
) -> Path | None: ...


def write_mate_config(
    mate_id: str, *, only_if_absent: bool = False, unbound: bool = False
) -> Path | None:
    """Write *mate_id*'s crewmate file as the RFC §5.4 minimal file: its identity
    and empty additions.

    With *unbound* (a create that writes the file before it publishes the
    binding), a binding of that name already in ``config.json`` refuses the
    write with :class:`~kiro_crew.memory_stores.MemberAlreadyExists`, so the
    create that lost the race leaves the winner's file as it is.

    The worker base (``kirocrew-mate-worker``) and the chat conductor
    (``kirocrew-mate-conductor``) are source-defined, so a new mate gets its
    baseline capabilities from them at projection time, and the file holds only
    what the owner later adds (Add abilities). No agent file on disk is read: a
    new crewmate is the source-defined worker exactly, so neither the machine's
    own ``~/.kiro/settings/mcp.json`` servers nor a template's prompt, servers,
    skills or limits reach it. Atomic at ``0o600``; an existing crewmate file is
    replaced, unless *only_if_absent* is set: then an existing file is kept as it
    is and ``None`` returned, though a file another instance wrote still raises
    :class:`ForeignMateFileError` (:func:`write_mate_spec`).
    """
    path = write_mate_spec(
        mate_id, minimal_mate_spec(mate_id), only_if_absent=only_if_absent, unbound=unbound
    )
    if path is not None:
        logger.info("wrote minimal Bot config %s", path)
    return path


def _carried_restrictions(mate_id: str, source: dict[str, Any]) -> dict[str, Any]:
    """*source*'s limits in crewmate-file shape: ``excludedTools`` and base-server switch-offs.

    Read from :func:`mate_config_migration.migration_file`, keeping only its
    restriction keys: ``excludedTools`` and each ``{"disabled": true}`` entry for a
    base server. Every per-server ``disabledTools`` the source names also joins
    ``excludedTools``, base server or not: the file does not copy a server entry
    verbatim, so a limit left inside one would be lost. With the worker base
    unreadable, every exclusion and per-server tool limit is still kept as
    ``excludedTools``, and every server it
    switches off is kept as ``{"disabled": true}``: the base is generated at boot,
    so a switch-off dropped now would launch that server once the base is back. A
    switch-off naming no base server launches nothing. A failure here fails the
    add rather than writing a file without the template's limits.
    """
    from kiro_crew.mate_config_migration import _worker_base, migration_file
    from kiro_crew.mate_worker import disabled_tool_refs
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    tool_limits = disabled_tool_refs(source.get("mcpServers"))
    try:
        base = _worker_base()
    except Exception:  # noqa: BLE001 - an unreadable base keeps every named limit
        logger.warning("worker base unreadable; carrying every limit the template names")
        raw = source.get("excludedTools")
        excluded = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
        excluded += tool_limits
        out_fallback: dict[str, Any] = {}
        if excluded:
            out_fallback["excludedTools"] = list(dict.fromkeys(excluded))
        servers = source.get("mcpServers")
        muted = {
            name: {"disabled": True}
            for name, entry in (servers if isinstance(servers, dict) else {}).items()
            if isinstance(name, str) and isinstance(entry, dict) and mcp_entry_is_muted(entry)
        }
        if muted:
            out_fallback["mcpServers"] = muted
        return out_fallback
    full = migration_file(mate_id, base, source)
    out: dict[str, Any] = {}
    kept = [t for t in (full.get("excludedTools") or []) if isinstance(t, str)]
    excluded_all = list(dict.fromkeys([*kept, *tool_limits]))
    if excluded_all:
        out["excludedTools"] = excluded_all
    switched_off = {
        name: entry
        for name, entry in (full.get("mcpServers") or {}).items()
        if entry == {"disabled": True}
    }
    if switched_off:
        out["mcpServers"] = switched_off
    return out


#: Which instance wrote each crewmate file: ``{"<mate id>": "<data home>"}``.
_OWNERS_FILE = "owners.json"


def _owners_path() -> Path:
    return paths_mod.mate_agents_dir().parent / _OWNERS_FILE


@contextlib.contextmanager
def _owners_lock() -> Iterator[None]:
    """Hold the cross-process lock over the owner record. Raises ``OSError`` past its ceiling."""
    lock_path = _owners_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with platform_compat.open_lock_file(lock_path) as fd, platform_compat.flock_exclusive(fd):
        yield


def _this_home() -> str:
    return str(paths_mod.data_home().resolve())


#: Largest owner record read; a bigger one reads as unreadable (its JSON is cut off).
MAX_OWNERS_BYTES = 4 * 1024 * 1024


def _read_owner_bytes(path: Path) -> bytes:
    """The owner record's bytes: parent pinned, the leaf no-follow and regular, bounded.

    The parent chain is pinned (:func:`pinned_fs.open_in_pinned_parent`) where the
    platform can pin, else the leaf is opened by
    :func:`platform_compat.open_file_no_reparse`. More than :data:`MAX_OWNERS_BYTES`
    raises ``portability_bot_types.BoundedReadError`` (a ``ValueError``).
    """
    import stat

    from kiro_crew.portability_bot_types import read_fd_at_most

    if pinned_fs.supports_pinned_walk():
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = pinned_fs.open_in_pinned_parent(
            os.path.realpath(path.parent),
            path.name,
            flags=flags,
            mode=0,
            what="the Bot owner record",
            refusal=OSError,
        )
    else:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        return read_fd_at_most(fd, MAX_OWNERS_BYTES)
    finally:
        os.close(fd)


def _read_owners() -> dict[str, str]:
    """The owner record. Raises :class:`MateConfigError` when it exists but is unreadable.

    Read by :func:`_read_owner_bytes` (a link or a non-regular file at the record's
    name refused, at most :data:`MAX_OWNERS_BYTES`) and decoded as strict UTF-8 before
    it is parsed, so bytes that are not UTF-8 (an encoded surrogate inside a string
    included) are an unreadable record, never a record read some other way.
    """
    path = _owners_path()
    if not os.path.lexists(path):
        return {}
    try:
        raw = json.loads(_read_owner_bytes(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise MateConfigError(f"the Bot owner record {path} is unreadable") from exc
    if not isinstance(raw, dict):
        raise MateConfigError(f"the Bot owner record {path} is not an object")
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def _owners_bytes(owners: dict[str, str]) -> bytes:
    """The bytes the owner record holding *owners* is stored as. The one serializer.

    :func:`text_bytes` of the record's text: what :func:`atomic_write` puts on disk for
    it on this platform, CRLF where text mode writes it. Each writer hands
    :func:`atomic_write` these same bytes, so the bytes measured here are the bytes
    stored. Raises :class:`OwnerRecordFull` when they are more than
    :data:`MAX_OWNERS_BYTES`, the bound :func:`_read_owner_bytes` puts on the stored
    file: no writer stores a record that reads as unreadable for its size.
    """
    data = text_bytes(json.dumps(owners, indent=2, sort_keys=True) + "\n")
    if len(data) > MAX_OWNERS_BYTES:
        raise OwnerRecordFull(
            f"the Bot owner record {_owners_path()} would be {len(data)} bytes, "
            f"over its limit of {MAX_OWNERS_BYTES}"
        )
    return data


def refuse_foreign_file(mate_id: str) -> None:
    """Raise :class:`MateConfigError` when another instance keeps *mate_id*'s file.

    :func:`_refuse_foreign_file` under the owner lock, for a caller that records
    something about the Bot before it writes the file. Raises ``OSError`` past
    the lock's ceiling.
    """
    with _owners_lock():
        _refuse_foreign_file(mate_id, _read_owners())


def _refuse_foreign_file(mate_id: str, owners: dict[str, str]) -> None:
    """Refuse to replace *mate_id*'s file when another instance wrote it.

    The crewmate folder sits under the Kiro home, which instances with separate
    data homes can share, so the same crewmate name in two of them names one
    file. A file this instance wrote (or one with no owner on record, from
    before the record) may be replaced; one another instance wrote may not.
    """
    owner = owners.get(mate_id)
    if owner and owner != _this_home() and mate_config_path(mate_id).is_file():
        raise ForeignMateFileError(
            f"another Kiro Crew instance ({owner}) already keeps a Bot file named "
            f"{mate_id!r} in this Kiro home; rename the Bot"
        )


def _refuse_bound_name(mate_id: str) -> None:
    """Refuse when ``config.json`` on disk already binds *mate_id*. Under the owner lock.

    Every other create publishes its binding before it writes the Bot's file
    (:func:`adopt_own_file`), and that write waits on this lock, so a file
    holding another Bot's additions always has its binding on disk by now.
    """
    from kiro_crew.memory_stores import MemberAlreadyExists

    if _is_bound(mate_id):
        raise MemberAlreadyExists(f"Bot {mate_id!r} was created concurrently; reload the roster")


def _is_bound(mate_id: str) -> bool:
    """Whether ``config.json`` or ``config.local.json`` on disk binds *mate_id*.

    Fails closed: a roster that cannot be read may hold this Bot, so it raises
    the refusal the memory provisioning gives that roster
    (:class:`~kiro_crew.memory_stores.UnknownMemoryStore`).
    """
    from kiro_crew.config.loader import (
        ConfigReadError,
        config_local_path,
        config_path,
        read_config_for_update,
    )
    from kiro_crew.memory_stores import UnknownMemoryStore

    for path in (config_path(), config_local_path()):
        try:
            agents = read_config_for_update(path).get("agents", {})
        except ConfigReadError as exc:
            raise UnknownMemoryStore("agent or memory store configuration is unreadable") from exc
        if not isinstance(agents, dict):
            raise UnknownMemoryStore("agent or memory store configuration is unreadable")
        if mate_id in agents:
            return True
    return False


def capture_mate_config(mate_id: str) -> dict[str, Any]:
    """What a create may change for *mate_id*, read under the owner lock.

    The file's bytes (``None`` when absent), its owner entry (``None`` when
    absent) and whether the dispatch snapshot names it, for
    :func:`restore_mate_config`. Raises :class:`MateConfigError` when it cannot read.
    """
    from kiro_crew.config import loader_snapshots

    path = mate_config_path(mate_id)
    try:
        with _owners_lock():
            return {
                "bytes": path.read_bytes() if path.is_file() else None,
                "owner": _read_owners().get(mate_id),
                "published": mate_id in loader_snapshots._MATERIALIZED_MATE_ONLY,
            }
    except OSError as exc:
        raise MateConfigError(
            f"could not read Bot config for {mate_id!r} at {path}: {exc}"
        ) from exc


def restore_mate_config(mate_id: str, prior: dict[str, Any]) -> None:
    """Put *mate_id*'s file, owner entry and snapshot entry back as *prior* found them.

    For a create whose binding did not land, whichever step failed: each part is
    compared with *prior* and rewritten only when it differs, so a step that
    never ran changes nothing. Under the owner lock; nothing changes when
    ``config.json`` binds the name by now (another create won it) or cannot be
    read, or another instance owns the file. The owner record's bytes are built
    before any part is put back (:func:`_owners_bytes`), so a record over its size
    limit leaves the file and the record as they are. Best effort: a failure is
    logged, and the create's own refusal stands.
    """
    from kiro_crew.config import loader_snapshots
    from kiro_crew.config.loader import publish_mate_agents, retract_mate_agent
    from kiro_crew.memory_stores import UnknownMemoryStore

    path, old = mate_config_path(mate_id), prior["bytes"]
    try:
        with _owners_lock():
            owners = _read_owners()
            if owners.get(mate_id) not in (None, _this_home()) or _is_bound(mate_id):
                return
            record: bytes | None = None
            if owners.get(mate_id) != prior["owner"]:
                if prior["owner"] is None:
                    owners.pop(mate_id, None)
                else:
                    owners[mate_id] = prior["owner"]
                # Built before any part is put back: a record over its limit
                # (OwnerRecordFull) stops the restore with nothing changed.
                record = _owners_bytes(owners)
            if old is None:
                path.unlink(missing_ok=True)
            elif not path.is_file() or path.read_bytes() != old:
                atomic_write(path, old, fsync=True, mode=0o600)
            if record is not None:
                atomic_write(_owners_path(), record, mode=0o600)
            published = mate_id in loader_snapshots._MATERIALIZED_MATE_ONLY
            if published and not prior["published"]:
                retract_mate_agent(mate_id)
            elif prior["published"] and not published:
                publish_mate_agents([mate_id])
    except (OSError, MateConfigError, UnknownMemoryStore) as exc:
        logger.warning("could not restore the Bot file %r: %s", mate_id, exc)


def _stage_spec(path: Path, text: str) -> str:
    """Write *text* to a synced ``0o600`` temp file beside *path*; return its name."""
    return stage_replacement(path, text, mode=0o600)


def _publish_if_absent(path: Path, text: str) -> bool:
    """Create *path* holding *text* only where no entry exists; True when created.

    The content is staged and synced first, then moved onto the name with a
    no-replace publish, so a file that appeared at *path* after any earlier check
    is never touched (the publish raises ``FileExistsError``), and no reader ever
    sees a partly written file, except on a filesystem with neither a no-replace
    rename nor hard links, where the publish is an exclusive create under the owner
    lock. The publish is :func:`_publish_noreplace`.
    """
    staged = _stage_spec(path, text)
    try:
        _publish_noreplace(Path(staged), path, text)
    except FileExistsError:
        return False
    finally:
        discard_replacement(staged)
    return True


#: ``os.link`` errors that mean the filesystem has no hard links (rather than a name
#: already there, which is ``FileExistsError``).
_NO_HARD_LINK_ERRNOS: frozenset[int] = frozenset(
    getattr(errno, name)
    for name in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "ENOSYS", "EMLINK")
    if hasattr(errno, name)
)


def _create_exclusive(path: Path, text: str) -> None:
    """Create *path* holding *text*, failing with ``FileExistsError`` when any entry is there.

    The last no-replace publish, for a filesystem with neither a no-replace rename nor
    hard links, through ``pinned_fs.write_new_file_pinned`` under a descriptor of the
    parent: ``O_CREAT|O_EXCL|O_NOFOLLOW`` at ``0o600``, the bytes written, the file and
    then the directory synced, and on any failure the name it created removed only
    while it still holds that file. Unlike a rename or a link it is not atomic for a
    reader, so the caller holds the owner lock every crewmate file writer takes. Not
    reached on Windows, whose publish is ``os.rename`` (through ``rename_with_retry``).
    """
    dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        pinned_fs.write_new_file_pinned(
            dir_fd, path.name, text.encode("utf-8"), mode=0o600, fsync=True
        )
    finally:
        os.close(dir_fd)


def _publish_noreplace(staged: Path, path: Path, text: str) -> None:
    """Move *staged* (holding *text*) onto the absent *path*, never replacing an entry there.

    On Windows ``os.rename`` (through ``rename_with_retry``, which retries a sharing
    violation and never a ``FileExistsError``) refuses an existing destination,
    so it is the no-replace publish there. Elsewhere it is an atomic no-replace
    rename where the platform has one, else a hard link of the staged file, and on a
    filesystem without hard links an exclusive create of *path*
    (:func:`_create_exclusive`). Every way, an entry already at *path* raises
    ``FileExistsError``.
    """
    if platform_compat.IS_WINDOWS:
        rename_with_retry(staged, path)
        return
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        dir_fd = -1
    if dir_fd >= 0:
        try:
            platform_compat.rename_noreplace(
                staged.name, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd
            )
            return
        except NotImplementedError:
            pass
        finally:
            os.close(dir_fd)
    try:
        os.link(staged, path)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _NO_HARD_LINK_ERRNOS:
            raise
        _create_exclusive(path, text)


@overload
def write_mate_spec(
    mate_id: str,
    spec: dict[str, Any],
    *,
    only_if_absent: Literal[False] = ...,
    unbound: bool = ...,
) -> Path: ...


@overload
def write_mate_spec(
    mate_id: str, spec: dict[str, Any], *, only_if_absent: bool, unbound: bool = ...
) -> Path | None: ...


def write_mate_spec(
    mate_id: str,
    spec: dict[str, Any],
    *,
    only_if_absent: bool = False,
    unbound: bool = False,
) -> Path | None:
    """Write *spec* as *mate_id*'s crewmate file and publish it to the dispatch snapshot.

    The one writer of every creation path. Publishing in the same call puts the
    next chat on the conductor (:func:`kiro_crew.mate_worker.is_mate_owned_agent`
    reads the snapshot). Atomic at ``0o600``; refuses another instance's file
    (:func:`_refuse_foreign_file`, raising :class:`ForeignMateFileError`), and with
    *unbound* refuses a name ``config.json`` already binds (:func:`write_mate_config`).

    With *only_if_absent* the write happens only where nothing is at the path:
    under the owner lock an existing entry (a file, a link, anything) is kept
    byte-for-byte and ``None`` returned, with no owner record and no publish; a
    file that appears after that check is kept too (:func:`_publish_if_absent`).
    With both, the *unbound* refusal comes first: a bound name raises even where
    *only_if_absent* would keep the existing file, so a create that lost the race
    is never reported as a file kept.

    A write that adds this instance to the owner record builds the record's bytes
    first (:func:`_owners_bytes`). A record over its size limit raises
    :class:`OwnerRecordFull` before the file is written or published, so nothing
    changes.
    """
    from kiro_crew.config.loader import publish_mate_agents
    from kiro_crew.mate_worker import drop_partial_platform_servers

    _refuse_unsafe_name(mate_id)
    _refuse_service_name(mate_id)
    # A platform server comes from the gateway; an entry that only switches one
    # on or off would be a server with no transport in this file.
    drop_partial_platform_servers(spec)
    path = mate_config_path(mate_id)
    text = mate_spec_text(spec)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Two instances sharing this Kiro home can write the same name at once
        # (both migrating after an upgrade). The owner check and both writes run
        # under one cross-process lock, so the second sees the first's owner.
        with _owners_lock():
            owners = _read_owners()
            _refuse_foreign_file(mate_id, owners)
            if unbound:
                _refuse_bound_name(mate_id)
            if only_if_absent and os.path.lexists(path):
                return None
            record: bytes | None = None
            if owners.get(mate_id) != _this_home():
                owners[mate_id] = _this_home()
                # Built before the file is written or published: a record over its
                # limit (OwnerRecordFull) refuses this write with no file changed.
                record = _owners_bytes(owners)
            if only_if_absent:
                if not _publish_if_absent(path, text):
                    return None
            else:
                atomic_write(path, text, fsync=True, mode=0o600)
            if record is not None:
                atomic_write(_owners_path(), record, mode=0o600)
    except OSError as exc:
        raise MateConfigError(
            f"could not write Bot config for {mate_id!r} at {path}: {exc}"
        ) from exc
    publish_mate_agents([mate_id])
    return path


def adopt_own_file(name: str) -> str:
    """Give crewmate *name* its own file and point its binding at it. Blocking.

    The eager create (RFC §5.4): writes the minimal, source-free file
    (:func:`write_mate_config`) and repoints ``kiro_agent`` from the binding's
    starting template to *name*; the template's own file is not read. Returns
    ``copied``, ``no_binding``, ``no_source`` or ``already_owned``; raises
    :class:`MateConfigError` when it cannot write.
    """
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
    from kiro_crew.memory_stores import persist_member_config

    _invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    binding = cfg.agents.get(name)
    if binding is None:
        return "no_binding"
    source = binding.kiro_agent
    if not source:
        return "no_source"
    if source == name:
        # Already owns its id (a re-create path, or already migrated).
        return "already_owned"
    if user_agent_named(name):
        # The binding would name a user-level agent, and the crewmate would run it.
        raise MateConfigError(
            f"a user-level agent is already named {name!r}, so the Bot's own file "
            "could not be used under that name; rename the Bot"
        )
    prior_store = binding.memory_store
    write_mate_config(name)
    binding.kiro_agent = name
    persist_member_config(cfg, name, expected_store=prior_store, changed_fields={"kiro_agent"})
    return "copied"
