"""Startup migration: move every EXISTING crewmate onto its worker and its own file.

RFC *mate-owned-agent-config* §6; the steps are in ``crew-mode.md``, "Existing
Bots move at startup". Per crewmate whose ``kiro_agent`` does not yet name
its own file: read and govern the agent it runs on, build the file from what that
agent adds to the worker base (:func:`kiro_crew.mate_worker.worker_additions`),
dry-run the merge (:func:`plan_move`: nothing gained and no limit loosened; a
grant that would be gained is withheld for the capability card, a loss moves
anyway and is named in the crewmate's one notice; an unreadable agent moves onto
the default template), write and re-check the file, then,
once every candidate is proven,
repoint each binding under the create path's optimistic lock and move its
pre-upgrade threads (:func:`repoint_moved_threads`).

Everything carried over is the crewmate's file content, so the worker's catalog
reports it as already there and no capability card is ever raised for it
(``mate_capability_catalog.worker_has``).

Nothing is deleted, so pointing ``kiro_agent`` back rolls a crewmate's new chats
back; threads already moved stay on the conductor (``repointed`` is a record, not
an undo). ``~/.kiro/mates/migrated.json`` keeps it from moving again. Idempotent, best
effort per crewmate, never raises, and never gates readiness. The user-level
agents dir and the mate dir come from their own helpers
(:func:`kiro_crew.config.paths.kiro_agents_dir`, ``mate_agents_dir``), which an
isolated instance can resolve to different roots.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import logging
import os
from typing import Any, Callable

from kiro_crew import platform_compat
from kiro_crew.agent_files import AGENT_FILENAME, is_mate_service_agent
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.build_reuse import one_build
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.hook_event_governance import CARRIED_NAME_KEY
from kiro_crew.mate_config import (
    MateConfigError,
    _resolved_source_spec,
    has_mate_config,
    mate_id_of_file,
    source_agents_dir,
    write_mate_spec,
)
from kiro_crew.mate_ledger_lock import ledger_lock, ledger_transaction
from kiro_crew.mate_restriction_carry import (  # noqa: F401 - carried_policy: import path
    _GRANT_ONLY_SETTINGS,
    _drop_hold,
    _limiting_settings,
    carried_policy,
    carry_restrictions,
    record_carry,
)
from kiro_crew.mate_spec_policy import POLICY_KEYS, SpecPolicyUncarried, object_form_hooks
from kiro_crew.mate_worker import (
    MATE_CONDUCTOR_AGENT,
    MATE_WORKER_AGENT,
    covered_by,
    disabled_tool_refs,
    merge_worker_spec,
    worker_additions,
)
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.user_json import copy_json_document

logger = logging.getLogger(__name__)

#: How many differences a skip reason names before it says "and N more".
_REASON_ITEMS = 5

#: The ``migrated.json`` key: a crewmate whose move began and is not wholly finished -> what
#: :func:`finish_moves` needs to finish it. An entry means the limits its move recorded stand.
_UNFINISHED_KEY = "unfinished"

#: The default template a binding with an empty ``kiro_agent`` chats on.
_DEFAULT_TEMPLATE = AGENT_FILENAME.removesuffix(".json")


@dataclasses.dataclass
class MigrationReport:
    migrated: list[str] = dataclasses.field(default_factory=list)
    copy_failed: dict[str, str] = dataclasses.field(default_factory=dict)
    dry_run_failed: dict[str, str] = dataclasses.field(default_factory=dict)
    repoint_failed: dict[str, str] = dataclasses.field(default_factory=dict)
    #: Kept for callers that read it; an unreadable agent now moves onto the
    #: default template (``moved_from_default``), so nothing lands here.
    skipped_no_source: list[str] = dataclasses.field(default_factory=list)
    #: Moved although its worker does not grant exactly what its old agent did:
    #: per crewmate, the sentence its one notice names (what it lost, what was withheld).
    moved_with_changes: dict[str, str] = dataclasses.field(default_factory=dict)
    #: Moved onto the default template because the agent it ran on was unreadable.
    moved_from_default: list[str] = dataclasses.field(default_factory=list)
    #: Per crewmate, the pre-upgrade DM threads moved onto its conductor.
    threads_repointed: dict[str, list[str]] = dataclasses.field(default_factory=dict)
    #: Used rows with no ``member_id`` given one and their own V2 store, then moved.
    identities_minted: list[str] = dataclasses.field(default_factory=list)


def _ledger_path():
    return paths_mod.mate_agents_dir().parent / "migrated.json"


class LedgerUnreadable(Exception):
    """``migrated.json`` exists but cannot be read as the ledger."""


def _read_ledger() -> dict[str, Any]:
    """``migrated.json`` as written, ``{}`` when it is absent.

    Raises :class:`LedgerUnreadable` when it exists but cannot be read or is not
    an object: read as empty, it would move every rolled-back crewmate again and
    the next write would drop the thread passes it still owes.
    """
    try:
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise LedgerUnreadable(f"{_ledger_path()} is unreadable") from exc
    if not isinstance(data, dict):
        raise LedgerUnreadable(f"{_ledger_path()} is not an object")
    return data


def _write_ledger(data: dict[str, Any]) -> None:
    """Rewrite the ledger in place; every caller holds ``mate_ledger_lock.ledger_lock``.

    A running Linux sandbox bind-mounts the ledger read-only, and a rename over it
    would detach that seal, so the record keeps its inode.
    """
    from kiro_crew.atomic_write import rewrite_in_place

    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    rewrite_in_place(path, json.dumps(data, indent=2) + "\n", restrict_to_owner=True)


def _names(data: dict[str, Any]) -> set[str]:
    names = data.get("migrated")
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def _member_id(name: str) -> str:
    """The immutable ``member_id`` of crewmate *name*, ``""`` when unreadable."""
    try:
        record = KiroCrewConfig.load().agents.get(name)
    except Exception:  # noqa: BLE001 - an unreadable config names no identity
        return ""
    return str(getattr(record, "member_id", "") or "") if record is not None else ""


def _moved_ids(data: dict[str, Any]) -> dict[str, str]:
    ids = data.get("migrated_ids")
    if not isinstance(ids, dict):
        return {}
    return {k: v for k, v in ids.items() if isinstance(k, str) and isinstance(v, str)}


def _already_moved(data: dict[str, Any], name: str, member_id: str) -> bool:
    """Whether the crewmate *name* with *member_id* was moved before.

    A name moved under another ``member_id`` was deleted and made again, so the
    new crewmate is not moved yet. A name recorded with no id (a ledger from
    before the ids) still counts as moved.
    """
    if name not in _names(data):
        return False
    recorded = _moved_ids(data).get(name)
    return recorded is None or recorded == member_id


@ledger_transaction
def _record_migrated(
    name: str,
    source: str = "",
    *,
    moved: bool = True,
    reason: str = "",
    unfinished: dict[str, Any] | None = None,
    member_id: str | None = None,
) -> None:
    """Record *name* as moved (*moved*); with *source*, owe a repoint of its old threads.

    *source* is the agent the crewmate ran on before the move. Its entry under
    ``threads`` names it, so :func:`repoint_moved_threads` knows which records are
    the crewmate's pre-upgrade chats. Written with ``moved=False`` before the
    repoint (the intent), so a crash after the repoint still owes the threads.
    *reason* is how it moved, kept under ``reasons``. *unfinished* is what is left to do, kept
    for :func:`finish_moves`; ``None`` is nothing. *member_id* is the one its caller moved; the
    name may be another crewmate's by now.
    """
    data = _read_ledger()
    if member_id is None:
        member_id = _member_id(name)
    if moved:
        data["migrated"] = sorted(_names(data) | {name})
        ids = _moved_ids(data)
        if member_id:
            ids[name] = member_id
        else:
            ids.pop(name, None)
        data["migrated_ids"] = dict(sorted(ids.items()))
        if reason:
            reasons = data.get("reasons")
            reasons = reasons if isinstance(reasons, dict) else {}
            reasons[name] = reason
            data["reasons"] = dict(sorted(reasons.items()))
    _set_unfinished(data, name, unfinished)
    if source:
        threads = data.get("threads")
        threads = threads if isinstance(threads, dict) else {}
        entry = {"from": source, "repointed": [], "done": False}
        if member_id:
            entry["member_id"] = member_id
        old = threads.get(name)
        if not (isinstance(old, dict) and old.get("member_id") == member_id and member_id):
            # A new crewmate (or one made again under the same key) starts its own
            # entry; only the same crewmate's own entry, already in progress, stays.
            threads[name] = entry
        data["threads"] = threads
    _write_ledger(data)


def _set_unfinished(data: dict[str, Any], name: str, entry: dict[str, Any] | None) -> bool:
    """Make *entry* crewmate *name*'s unfinished move in *data*; whether *data* changed."""
    entries = data.get(_UNFINISHED_KEY)
    entries = dict(entries) if isinstance(entries, dict) else {}
    if entries.get(name) == entry:
        return False
    if entry is None:
        del entries[name]
    else:
        entries[name] = entry
    if entries:
        data[_UNFINISHED_KEY] = dict(sorted(entries.items()))
    else:
        data.pop(_UNFINISHED_KEY, None)
    return True


def _abandon_move(name: str) -> bool:
    """Drop the unfinished entry of a crewmate that stays where it was; whether none is left.

    Called before its held limits are dropped, which stay when this cannot be written: an
    entry with no limits behind it would be finished as a move that kept them.
    """
    try:
        with ledger_lock():
            data = _read_ledger()
            if _set_unfinished(data, name, None):
                _write_ledger(data)
        return True
    except Exception:  # noqa: BLE001 - logged; a limit left held only asks more, never less
        logger.warning("crewmate migration: %s's move not cleared", name, exc_info=True)
        return False


def _drop_moved_lineage(name: str) -> bool:
    """Drop the lineage of crewmate *name*'s private copy, which is gone; whether that is done.

    While a file of that name is there, the lineage stays: it may be the copy itself.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_state

    try:
        with agent_mod.agents_spec_lock(paths_mod.kiro_agents_dir()):
            if _shadowed_by_user_agent(name):
                return False
            info = agent_state.get_fork_info(name, strict=True)
            if info and info.get("private_to") == name:
                agent_state.clear_fork_info(name)
        return True
    except Exception:  # noqa: BLE001 - logged; the next start tries again
        logger.warning("crewmate migration: %s's lineage was not dropped", name, exc_info=True)
        return False


def finish_moves(cfg: KiroCrewConfig | None = None) -> list[str]:
    """Finish each move an earlier start made but could not record; the crewmates finished.

    A crewmate that runs on its own file has moved, even when the last writes of its move
    failed or the gateway stopped before them. Its completion is recorded from what the move
    wrote down before it began, and its private copy's lineage goes. One that does not is left
    for :func:`_candidates`. Never raises.
    """
    finished: list[str] = []
    try:
        entries = _read_ledger().get(_UNFINISHED_KEY)
        if not isinstance(entries, dict) or not entries:
            return finished
        cfg = cfg or KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - best effort; the next start tries again
        logger.warning("crewmate migration: unfinished moves were not read", exc_info=True)
        return finished
    for name, entry in sorted(entries.items()):
        try:
            binding = cfg.agents.get(name)
            if (
                binding is None
                or not isinstance(entry, dict)
                or binding.kiro_agent != name
                or entry.get("member_id") != binding.member_id
                or not has_mate_config(name)
                or _shadowed_by_user_agent(name)
            ):
                continue
            left = None if _drop_moved_lineage(name) else entry
            with ledger_lock():
                if _read_ledger().get(_UNFINISHED_KEY, {}).get(name) != entry:
                    continue  # another crewmate of this name began or ended its own move
                _record_done(name, entry, left)
        except Exception:  # noqa: BLE001 - one crewmate never stops the others
            logger.warning("crewmate migration: %s not recorded as moved", name, exc_info=True)
            continue
        logger.info(
            "crewmate migration: finished %s's move; old agent kept at %s",
            name,
            entry.get("archive", entry["from"]),
        )
        finished.append(name)
    return finished


def _record_done(name: str, entry: dict[str, Any], left: dict[str, Any] | None) -> None:
    """Record crewmate *name* as moved as its *entry* says, with *left* still to do."""
    source = entry["from"]
    if source:
        from kiro_crew.mate_policy_repair import mark_checked

        # Moved with every limit carried or held: the startup repair, meant for a Bot an
        # earlier release moved, is not owed. First, so the entry outlives a failure here.
        mark_checked(name)
    _record_migrated(
        name, source, reason=entry["reason"], unfinished=left, member_id=entry["member_id"]
    )


def _dm_thread_keys(slugs: set[str]) -> list[str]:
    """The session keys of every DM thread transcript whose slot names one of *slugs*.

    Read from file names only; returned as ``dashboard:<slot key>``. No sessions
    folder means no threads; any other error listing it raises ``OSError``.
    """
    from kiro_crew.history_files import _sessions_dir
    from kiro_crew.members import slug_from_dm_slot_key

    prefix = "dashboard_"
    keys: list[str] = []
    try:
        with os.scandir(_sessions_dir()) as entries:
            names = sorted(e.name for e in entries if e.name.endswith(".jsonl"))
    except FileNotFoundError:
        return keys
    for filename in names:
        stem = filename[: -len(".jsonl")]
        if not stem.startswith(prefix):
            continue
        slot = stem[len(prefix) :]
        if slug_from_dm_slot_key(slot) in slugs:
            keys.append(f"dashboard:{slot}")
    return keys


def _repoint_member_threads(member_id: str, slugs: set[str], source: str) -> tuple[list[str], bool]:
    """Move *member_id*'s pre-upgrade DM threads from *source* onto the conductor.

    Only a persistent ``member`` record carrying *member_id* and running *source*
    moves, and only its ``template_id`` changes, by compare-and-set
    (``bind_session_execution``), so memory routing stays. Returns the keys moved
    and whether every thread was read and written (False leaves the pass owed).
    """
    from kiro_crew.execution_context import bind_session_execution, read_session_execution

    moved: list[str] = []
    complete = True
    try:
        keys = _dm_thread_keys(slugs)
    except OSError:  # an unlistable sessions folder leaves the pass owed
        logger.warning("crewmate migration: the sessions folder could not be listed", exc_info=True)
        return moved, False
    for key in keys:
        try:
            current = read_session_execution(key)
        except Exception:  # noqa: BLE001 - an unreadable record stays as it is
            logger.warning("crewmate migration: thread %s could not be read", key, exc_info=True)
            complete = False
            continue
        if (
            current is None
            or current.member_id != member_id
            or current.selection_kind != "member"
            or current.template_id != source
            or current.memory_mode != "persistent"
        ):
            continue
        conductor = dataclasses.replace(current, template_id=MATE_CONDUCTOR_AGENT)
        try:
            bind_session_execution(
                key, conductor, replace_existing=True, expected=current, vouch=False
            )
        except Exception:  # noqa: BLE001 - a record that moved meanwhile is left
            logger.warning("crewmate migration: thread %s was not repointed", key, exc_info=True)
            complete = False
            continue
        moved.append(key)
    return moved, complete


@ledger_transaction
def repoint_moved_threads() -> dict[str, list[str]]:
    """Put every moved crewmate's pre-upgrade DM threads on its conductor. Never raises.

    An old thread's own execution record names its old agent, so without this
    it keeps running there. Owed per ``migrated.json`` entry with a ``from`` and
    no ``done``; a rolled-back or removed crewmate is left alone. Moved keys go
    under ``repointed`` and ``done`` is set once every thread was read.
    """
    out: dict[str, list[str]] = {}
    try:
        data = _read_ledger()
        threads = data.get("threads")
        if not isinstance(threads, dict):
            return out
        pending = {
            name: entry
            for name, entry in threads.items()
            if isinstance(entry, dict)
            and not entry.get("done")
            and isinstance(entry.get("from"), str)
            and entry["from"]
        }
        if not pending:
            return out
        from kiro_crew.members import member_slug

        cfg = KiroCrewConfig.load()
        for name, entry in pending.items():
            binding = cfg.agents.get(name)
            member_id = str(getattr(binding, "member_id", "") or "").strip()
            if binding is None or not member_id or binding.kiro_agent != name:
                continue
            if _shadowed_by_user_agent(name):
                # Its binding names a user-level agent, not its own file, so its
                # chat does not run on the conductor; its threads stay with it.
                continue
            slugs = {member_id}
            try:
                slugs.add(member_slug(name, cfg))
            except Exception:  # noqa: BLE001 - the id alone still finds its threads
                pass
            moved, complete = _repoint_member_threads(member_id, slugs, entry["from"])
            entry["repointed"] = sorted(set(_strings(entry.get("repointed"))) | set(moved))
            entry["done"] = complete
            out[name] = moved
            if moved:
                logger.info(
                    "crewmate migration: %s's %d earlier thread(s) now run on its conductor",
                    _label(cfg, name),
                    len(moved),
                )
        _write_ledger(data)
    except Exception:
        logger.warning("crewmate migration: earlier threads were not repointed", exc_info=True)
    return out


def _shadowed_by_user_agent(name: str) -> bool:
    """Whether a user-level agent declares *name*, so a crewmate file *name* is never read.

    Unreadable answers True, so the crewmate stays where it is.
    """
    from kiro_crew.agent import agent_spec_path

    try:
        return agent_spec_path(name, agents_dir=paths_mod.kiro_agents_dir()) is not None
    except (OSError, ValueError):
        return True


def _crew_owned_shadow(cfg: KiroCrewConfig, name: str) -> Any:
    """The user-level spec shadowing crewmate *name*, when Kiro Crew owns it, else ``None``.

    Kiro Crew owns it when it is this crewmate's own private copy: a fork whose
    lineage names *name* as the crew it is private to, that *name*'s binding runs
    (the corroboration the fork refresh requires), and that resolves to exactly one
    JSON file. Anything else (a spec the user or a package wrote, two files claiming
    the name, an unreadable lineage) is not Kiro Crew's to move.
    """
    from kiro_crew import agent_state
    from kiro_crew.agent import agent_spec_path

    try:
        info = agent_state.get_fork_info(name, strict=True)
        binding = cfg.agents.get(name)
        if not info or info.get("private_to") != name or binding is None:
            return None
        if getattr(binding, "kiro_agent", "") != name:
            return None
        path = agent_spec_path(name, agents_dir=paths_mod.kiro_agents_dir())
    except Exception:  # noqa: BLE001 - not provably Crew's, so it stays
        return None
    if path is None or path.suffix != ".json":
        return None
    # Retiring it must leave nothing else claiming the name: a markdown twin or a
    # stem match the resolver hid would shadow the crewmate file just the same.
    # A file that cannot be read may be such a claimant, so it keeps it too.
    from kiro_crew.agent import name_has_another_claimant

    if name_has_another_claimant(name, path, paths_mod.kiro_agents_dir()):
        return None
    return path


def _spec_digest(path: Any) -> str:
    """The SHA-256 of the spec at *path*; raises ``OSError`` when it cannot be read."""
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _retired_path(path: Any) -> Any:
    """Where the private copy *path* goes: the first of its names free in ``mates/retired/``."""
    retired = paths_mod.mate_agents_dir().parent / "retired"
    target = retired / path.name
    n = 1
    while target.exists():
        target = retired / f"{path.stem}.{n}{path.suffix}"
        n += 1
    return target


def _put_back(target: Any, path: Any) -> None:
    """Move a retired private copy *target* back to *path*, recorded as Crew's copy first, so
    the move's new change time cannot make its hooks read as the owner's."""
    from kiro_crew.host_import_ledger import crew_written

    payload = target.read_bytes()
    try:
        doc = json.loads(payload)
        hooks = doc.get("hooks") if isinstance(doc, dict) else True
    except ValueError:
        hooks = True  # hooks that cannot be told are recorded too
    with crew_written(path, hooks, payload=payload, copied=True):
        os.replace(target, path)


def _retire_shadow(
    cfg: KiroCrewConfig, name: str, path: Any, planned: str, entry: dict[str, str]
) -> bool:
    """Move crewmate *name*'s private copy *path* out of the agents folder and drop its lineage;
    whether the lineage went. Where it goes (:func:`_retired_path`) is picked under the lock and
    written into its unfinished *entry* first.

    The last step of its move, after the repoint, so a move that fails before it has nothing to
    put back. Kept under ``~/.kiro/mates/retired/``, so pointing the binding back and moving
    the file back is a rollback; the fork lineage goes, so the fork refresh and the spawn gate
    stop treating the crewmate's name as a fork. Done under the shared spec lock, which the
    fork refresh holds across its own read and rewrite of the copy. The copy is proved Crew's
    again inside it (:func:`_crew_owned_shadow`) and must still hold what the crewmate's file
    was made from (*planned*, its digest), so an edit made since is not left behind. A copy
    that does not, or that cannot be moved, stays as it is with its lineage and this raises: the
    crewmate keeps running on it and the next start resumes the move (:func:`_candidates`). The
    copy moves once the lineage's drop is written out and only its rename is left, so a full
    disk stops both or neither. Should that rename fail, the copy is put back and this raises.
    Should that fail too, on a full disk, the crewmate has moved all the same and runs on its own
    file, so this returns False, its held limits stay, and the lineage is left for the next start
    (:func:`finish_moves`).
    The agent snapshot is then rescanned, so new chats see the name as the crewmate's own file
    at once.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_state
    from kiro_crew.config.loader_snapshots import refresh_materialized_agents

    with agent_mod.agents_spec_lock(paths_mod.kiro_agents_dir()):
        if _crew_owned_shadow(cfg, name) != path or _spec_digest(path) != planned:
            raise MateConfigError(f"{name!r}'s private copy changed before it was retired")
        target = _retired_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        entry["archive"] = str(target)
        with ledger_lock():
            data = _read_ledger()
            _set_unfinished(data, name, entry)
            _write_ledger(data)
        dropped = True
        try:
            agent_state.clear_fork_info(name, before_landing=lambda: os.replace(path, target))
        except Exception:
            if target.exists():
                try:
                    _put_back(target, path)
                except Exception:  # noqa: BLE001 - logged below; the copy stays where it went
                    dropped = False
            if dropped:
                raise
            logger.warning("crewmate migration: %s's lineage was not dropped", name, exc_info=True)
        if not target.exists():  # its lineage went meanwhile, so nothing was dropped or moved
            raise MateConfigError(f"{name!r}'s private copy changed before it was retired")
    refresh_materialized_agents(heal_default=False)
    logger.info("crewmate migration: retired %s's private copy to %s", name, target)
    return dropped


#: The ``source`` of a row a person or a package sync wrote. An app writes its own
#: name there, and an app's crew is the app's to manage, never given an identity here.
_IDENTITY_SOURCES = frozenset({"kirocrew", "package", "aim"})


def _on_unowned_user_spec(agent_name: str) -> bool:
    """Whether *agent_name* is a user-level spec Kiro Crew does not own.

    Not one of Kiro Crew's own specs, not the conductor or worker, not a private
    copy (a fork), and present in the user-level agents folder.
    """
    from kiro_crew import agent_state
    from kiro_crew.agent import agent_spec_path
    from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES

    if not agent_name or is_mate_service_agent(agent_name):
        return False
    if agent_name in {name.removesuffix(".json") for name in OWNED_KIRO_AGENT_FILES}:
        return False
    try:
        if agent_state.get_fork_info(agent_name, strict=True):
            return False
        return agent_spec_path(agent_name, agents_dir=paths_mod.kiro_agents_dir()) is not None
    except Exception:  # noqa: BLE001 - not provably a user spec, so nothing is minted
        return False


def moved_from_agents() -> frozenset[str]:
    """Every agent a moved crewmate ran on before it moved (``threads.<name>.from``).

    A conversation that started before the move keeps the template its own record
    names, even once the binding names the crewmate's file, so these agents are
    still ones a crew session can start on. Raises :class:`LedgerUnreadable` when
    ``migrated.json`` exists but cannot be read.
    """
    threads = _read_ledger().get("threads")
    if not isinstance(threads, dict):
        return frozenset()
    return frozenset(
        entry["from"]
        for entry in threads.values()
        if isinstance(entry, dict) and isinstance(entry.get("from"), str) and entry["from"]
    )


def _unsafe_row(name: object, member_id: str) -> bool:
    """Whether row *name* or its *member_id* is not one path component; logs a warning.

    Both become file names (``mates/agents/<name>.json``, the member directory), so a
    stored row that names a path is left alone. The row's values are not logged.
    """
    from kiro_crew.members import is_single_path_component

    if is_single_path_component(name) and (not member_id or is_single_path_component(member_id)):
        return False
    logger.warning(
        "crewmate migration: row %r skipped: its name or member_id is not a single path component",
        str(name)[:40],
    )
    return True


def _mint_candidates(cfg: KiroCrewConfig) -> set[str]:
    """The used rows with no ``member_id`` that move once given an identity. Reads only.

    A row a person created or a package sync wrote, bound to a user-level spec Kiro
    Crew does not own, whose DM thread holds a turn (the evidence the synced-crewmate
    prune keeps a row on, ``crewmate_prune_migration._chatted``), is a crewmate the
    migration moves onto its conductor (owner decision, docs/decisions). Never
    ``default``, the default agent, a legacy built-in (``mate_worker.is_legacy_binding``)
    or an app's row; a row never chatted with is left for the prune. Nothing is written
    here: the identity is given only once the move is proven (:func:`_move_with_identity`).
    """
    from kiro_crew.crewmate_prune_migration import HistoryUnreadable, _chatted
    from kiro_crew.history_files import _sessions_dir
    from kiro_crew.mate_worker import is_legacy_binding

    out: set[str] = set()
    try:
        sessions_dir = _sessions_dir()
    except Exception:  # noqa: BLE001 - no history means nothing is shown used
        return out
    for name, binding in cfg.agents.items():
        if name in ("default", getattr(cfg, "default_agent", "")):
            continue
        if _unsafe_row(name, ""):
            continue
        if str(getattr(binding, "member_id", "") or "").strip():
            continue
        if is_legacy_binding(name, binding) or getattr(binding, "source", "") not in (
            _IDENTITY_SOURCES
        ):
            continue
        # Before the spec lookup, which reads every agent spec: most rows were never used.
        try:
            if not _chatted(cfg, name, sessions_dir):
                continue
        except HistoryUnreadable as exc:
            logger.info("crewmate migration: %r kept as it is: %s", name, exc)
            continue
        if _on_unowned_user_spec(getattr(binding, "kiro_agent", "")):
            out.add(name)
    return out


def _move_with_identity(
    cfg: KiroCrewConfig, name: str, *, source: str, before: Callable[[], None]
) -> None:
    """Give row *name* a ``member_id`` and its own V2 store and repoint it, in ONE publish.

    The store is allocated as the upgrade allocates it
    (``provision_member_memory(upgrade=True)``), so the row keeps the name-derived slug
    its DM binding and member directory already use. *before* (the ledger intent, a
    held limits) runs after the allocation and before the publish. The
    identity, the store and ``kiro_agent`` are then written together by one
    compare-and-set on ``kiro_agent`` == *source*, so a row is never left on its old
    agent with a new, empty store. Anything that fails before the publish lands retires
    the allocation and restores the in-memory binding, then re-raises.
    """
    from kiro_crew.memory_stores import (
        persist_member_config,
        provision_member_memory,
        retire_unpublished_allocation,
    )

    binding = cfg.agents[name]
    previous_store = binding.memory_store
    previous_member_id = binding.member_id
    try:
        provision_member_memory(cfg, name, upgrade=True)
        before()
        binding.kiro_agent = name
        persist_member_config(
            cfg,
            name,
            expected_store=previous_store,
            expected_values={"kiro_agent": source},
            changed_fields={"kiro_agent", "member_id", "memory_store"},
        )
    except BaseException:
        binding.kiro_agent = source
        allocated = binding.memory_store
        if allocated != previous_store:
            retire_unpublished_allocation(
                cfg,
                name,
                allocated,
                previous_store=previous_store,
                previous_member_id=previous_member_id,
            )
        raise
    logger.info("crewmate migration: %r is now a crewmate with its own memory", name)


def _candidates(
    cfg: KiroCrewConfig, minting: "set[str] | frozenset[str]" = frozenset()
) -> dict[str, str]:
    """Crewmates whose ``kiro_agent`` does not resolve to their own file yet.

    ``{member_name: source_agent}``, leaving out ``default``, bindings with no
    ``member_id``, ones already on their own file, and moved ones. A binding with
    no ``kiro_agent`` maps to ``""`` and is read as the default template.
    """
    from kiro_crew.agent import claimed_agent_names

    out: dict[str, str] = {}
    ledger = _read_ledger()
    claimed: frozenset[str] | None = None
    for name, binding in cfg.agents.items():
        if name == "default":
            continue
        member_id = str(getattr(binding, "member_id", "") or "").strip()
        if _unsafe_row(name, member_id):
            continue
        if not member_id and name not in minting:
            logger.debug("crewmate migration: %r has no member id; not a crewmate", name)
            continue
        if member_id and _already_moved(ledger, name, member_id):
            continue
        if is_mate_service_agent(name):
            # Its file would overwrite a spec Kiro Crew generates in the same folder.
            logger.warning(
                "crewmate migration: %r keeps its agent because a crewmate cannot be "
                "named after a spec Kiro Crew generates; rename it to move it",
                name,
            )
            continue
        source = getattr(binding, "kiro_agent", "")
        if not isinstance(source, str):
            continue
        # An empty ``kiro_agent`` chats on the default template
        # (``mate_worker.member_chat_agent``), so it moves as a row bound to that
        # template does (owner decision in docs/decisions, case N5); it stays recorded as ``""``,
        # the value the repoint compares against.
        if source == name and has_mate_config(name):
            # The folder is read once for all crewmates: a name no spec claims has no shadow.
            if claimed is None:
                claimed = claimed_agent_names(paths_mod.kiro_agents_dir())
            if name not in claimed or not _shadowed_by_user_agent(name):
                continue
            # A file that a user-level spec still shadows is not read yet: a move that
            # stopped before retiring its private copy is resumed.
        out[name] = source
    return out


def _row(binding: Any) -> tuple[Any, Any]:
    """What a move of *binding* is planned from: the agent it runs on and whose it is."""
    return getattr(binding, "kiro_agent", None), getattr(binding, "member_id", None)


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _servers(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, dict)}


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _grants(spec: dict[str, Any], base_servers: set[str]) -> set[tuple[str, ...]]:
    """What *spec* lets a session do, one token per grant.

    A base-declared server counts by name; others with their transport. An
    approval for a tool the spec excludes grants nothing.
    """
    servers = _servers(spec.get("mcpServers"))
    excluded = set(_strings(spec.get("excludedTools"))) | set(disabled_tool_refs(servers))
    out: set[tuple[str, ...]] = set()
    for name, entry in servers.items():
        out.add(("server", name))
        if name not in base_servers:
            transport = {
                k: v for k, v in entry.items() if k not in ("autoApprove", "disabledTools")
            }
            out.add(("transport", name, _canon(transport)))
        for tool in _strings(entry.get("autoApprove")):
            if f"@{name}/{tool}" not in excluded:
                out.add(("approve", f"@{name}/{tool}"))
    for ref in _strings(spec.get("allowedTools")):
        if ref not in excluded:
            out.add(("allow", ref))
    for ref in _strings(spec.get("tools")):
        out.add(("tool", ref))
    for key in ("resources", "skills"):
        for ref in _strings(spec.get(key)):
            out.add((key, ref))
    return out


def _token_text(token: tuple[str, ...]) -> str:
    kind = token[0]
    if kind == "server":
        return f"MCP server {token[1]!r}"
    if kind == "transport":
        return f"MCP server {token[1]!r} as defined"
    if kind in ("approve", "allow"):
        return f"running {token[1]} without asking"
    if kind == "tool":
        return f"tool {token[1]!r}"
    return f"{kind[:-1]} {token[1]!r}"


def _describe(label: str, tokens: set[tuple[str, ...]]) -> str:
    items = sorted(_token_text(t) for t in tokens)
    shown = ", ".join(items[:_REASON_ITEMS])
    more = len(items) - _REASON_ITEMS
    return f"{label} {shown}" + (f" and {more} more" if more > 0 else "")


def _hook_entries(spec: dict[str, Any]) -> set[tuple[str, str]]:
    """``(event, entry)`` per hook in *spec*, canonical, a carried name as ``<Event>/<name>``."""
    hooks = spec.get("hooks")
    if isinstance(hooks, list):
        from kiro_crew.mate_spec_policy import hook_names

        # The object-form entry the worker fires, named over the whole list; else by its own event.
        names = hook_names("", hooks)
        found: set[tuple[str, str]] = set()
        for e in hooks:
            twin = object_form_hooks([e], names) if isinstance(e, dict) else None
            named = (e.get("trigger") or e.get("event")) if isinstance(e, dict) else None
            raw = {(str(named or "hook"), _canon(e))}
            found |= raw if twin is None else _hook_entries({"hooks": twin})
        return found
    if not isinstance(hooks, dict):
        return set()
    out: set[tuple[str, str]] = set()
    for event, entries in hooks.items():
        for entry in entries if isinstance(entries, list) else [entries]:
            name = entry.get(CARRIED_NAME_KEY) if isinstance(entry, dict) else None
            tail = {CARRIED_NAME_KEY: name.partition("/")[2] if isinstance(name, str) else None}
            out.add((str(event), _canon({**entry, **tail} if isinstance(entry, dict) else entry)))
    return out


def _worker_withheld(base: dict[str, Any]) -> set[str]:
    """The tool references the worker base takes out of every crewmate's worker.

    The base's own ``excludedTools`` apply to every worker by design, so losing an
    approval for one of them is not a loss.
    """
    return set(_strings(base.get("excludedTools")))


def _ref_server(ref: str) -> str:
    """The server an ``@server`` / ``@server/tool`` reference names, ``""`` for a built-in."""
    return ref[1:].split("/", 1)[0] if ref.startswith("@") else ""


def _base_owned_servers(base: dict[str, Any]) -> set[str]:
    """The servers whose grants the worker base decides: its own and the platform's."""
    from kiro_crew.mate_worker import conductor_mcp_servers

    servers = set(_servers(base.get("mcpServers")))
    try:
        servers |= set(conductor_mcp_servers())
    except Exception:  # noqa: BLE001 - the base's own servers still answer
        logger.debug("crewmate migration: platform server list unreadable", exc_info=True)
    return servers


def _by_design(grant: tuple[str, ...], owned: set[str], withheld: set[str]) -> bool:
    """Whether *grant* is one the worker leaves out by design, not a loss.

    A tool the base excludes, or an approval or mount on a built-in or a base-owned
    server. Blocking.
    """
    kind = grant[0]
    if kind in ("approve", "allow"):
        ref = grant[1]
        return ref in withheld or not _ref_server(ref) or _ref_server(ref) in owned
    if kind == "tool":
        return grant[1] in withheld or _ref_server(grant[1]) in owned
    if kind in ("server", "transport"):
        return grant[1] in owned
    return False


def _covered_by_source(grant: tuple[str, ...], have_source: set[tuple[str, ...]]) -> bool:
    """Whether a ``tool`` or ``allow`` *grant* is covered by a broader one of the same kind."""
    kind = grant[0]
    if kind not in ("tool", "allow"):
        return False
    return covered_by(grant[1], (t[1] for t in have_source if t[0] == kind))


@dataclasses.dataclass
class Differences:
    """How the worker merged from a crewmate file differs from its old agent.

    Two kinds. A *loss* (a grant the old agent had that the worker does not, or
    its prompt) leaves the worker able to do less: the crewmate still moves and
    its user is told once (owner decision, ``docs/decisions``). A *loosening* (a grant
    gained, a switched-off server started, a hook or a ``permissions`` /
    ``toolsSettings`` restriction not kept) would let the worker do more than the
    old agent was allowed to. A gained grant or a started server keeps the
    crewmate where it is; a restriction the worker cannot keep is held instead
    (``mate_held_rules``), so the crewmate still moves and those calls ask a person.
    """

    lost: set[tuple[str, ...]] = dataclasses.field(default_factory=set)
    gained: set[tuple[str, ...]] = dataclasses.field(default_factory=set)
    relaunched: set[str] = dataclasses.field(default_factory=set)
    prompt_lost: bool = False
    hooks_lost: bool = False
    limits_lost: set[str] = dataclasses.field(default_factory=set)

    def loosening(self) -> str:
        """Why the worker would be allowed more than the old agent, else ``""``."""
        problems = []
        if self.gained:
            problems.append(_describe("its worker would gain", self.gained))
        if self.relaunched:
            problems.append(
                _describe("its worker would start", {("server", n) for n in self.relaunched})
                + " it had switched off"
            )
        if self.hooks_lost:
            problems.append("its hooks would not run on the worker")
        if self.limits_lost:
            problems.append(
                "its worker would not keep its " + " and ".join(sorted(self.limits_lost))
            )
        return "; ".join(problems)

    def losses(self) -> str:
        """What the old agent had that the worker lacks, for the user's notice, else ``""``."""
        parts = []
        if self.lost:
            parts.append(_describe("it no longer has", self.lost))
        if self.prompt_lost:
            parts.append("its old instructions were not carried over")
        return "; ".join(parts)

    def text(self) -> str:
        """Every difference, in the order :func:`dry_run` has always named them."""
        problems = []
        if self.lost:
            problems.append(_describe("its worker would lose", self.lost))
        if self.gained:
            problems.append(_describe("its worker would gain", self.gained))
        if self.relaunched:
            problems.append(
                _describe("its worker would start", {("server", n) for n in self.relaunched})
                + " it had switched off"
            )
        if self.prompt_lost:
            problems.append("its worker would not carry its prompt")
        if self.hooks_lost:
            problems.append("its hooks would not run on the worker")
        if self.limits_lost:
            problems.append(
                "its worker would not keep its " + " and ".join(sorted(self.limits_lost))
            )
        return "; ".join(problems)


def differences(
    base: dict[str, Any], source: dict[str, Any], mate_file: dict[str, Any]
) -> Differences:
    """How the worker merged from *mate_file* over *base* differs from *source*.

    It should keep every grant *source* has beyond the base and add none (what
    the base withholds by design, :func:`_by_design`, is no loss), carry the old
    prompt, run every hook and keep every restriction.
    """
    additions = worker_additions(base, mate_file)
    try:
        merged = merge_worker_spec(base, additions)
    except SpecPolicyUncarried:
        # A policy field that cannot land is judged as not carried at all.
        merged = merge_worker_spec(
            base, {k: v for k, v in additions.items() if k not in POLICY_KEYS}
        )
    base_servers = set(_servers(base.get("mcpServers")))
    have_base = _grants(base, base_servers)
    have_source = _grants(source, base_servers)
    have_merged = _grants(merged, base_servers)
    withheld = _worker_withheld(base)
    owned = _base_owned_servers(base)
    out = Differences()
    out.lost = {
        t for t in (have_source - have_base) - have_merged if not _by_design(t, owned, withheld)
    }
    # A mount or approval the old agent held through a broader selector of its own
    # (``*`` covers every ``@server``; ``@server`` covers ``@server/tool``) is not a
    # gain: the worker spells it per server, and withholding it would leave the
    # server declared but unmounted, so the worker could not call it at all.
    out.gained = {
        t for t in have_merged - (have_base | have_source) if not _covered_by_source(t, have_source)
    }
    # A server the old agent switched off stays off: the worker base declaring it
    # is no licence to launch it. Base-owned or not, this is a restriction to keep.
    merged_servers = _servers(merged.get("mcpServers"))
    out.relaunched = {
        name
        for name, entry in _servers(source.get("mcpServers")).items()
        if mcp_entry_is_muted(entry)
        and name in merged_servers
        and not mcp_entry_is_muted(merged_servers[name])
    }
    old_prompt, base_prompt, new_prompt = (
        p if isinstance(p, str) else ""
        for p in (source.get("prompt"), base.get("prompt"), merged.get("prompt"))
    )
    if old_prompt.strip() and old_prompt.strip() != base_prompt.strip():
        out.prompt_lost = old_prompt.strip() not in new_prompt
    out.hooks_lost = bool(_hook_entries(source) - _hook_entries(base) - _hook_entries(merged))
    # The worker merge carries the file's ``permissions`` and ``toolsSettings``
    # (``mate_spec_policy``); a restriction there (a deny or ask rule, an
    # ``exclude``, a ``toolsSettings`` entry such as ``fs_write.deniedPaths``) the
    # merged worker does not hold would be lost.
    out.limits_lost = {k for k, _ in _restrictions(source) - _restrictions(merged)}
    return out


def dry_run(base: dict[str, Any], source: dict[str, Any], mate_file: dict[str, Any]) -> str:
    """Why the merged worker would not grant exactly its old capabilities, else ``""``.

    Every difference :func:`differences` finds, as one sentence for a reader.
    """
    return differences(base, source, mate_file).text()


def _without(spec: dict[str, Any], key: str, drop: Any) -> None:
    """Drop from list *key* of *spec* every item *drop* answers True for, if *key* is there."""
    if key in spec:
        spec[key] = [item for item in _strings(spec.get(key)) if not drop(item)]


def _strip_grants(spec: dict[str, Any], tokens: set[tuple[str, ...]]) -> dict[str, Any]:
    """*spec* with every grant in *tokens* taken out of it; *spec* is not changed.

    The planned file of a crewmate whose worker would gain something its old
    agent never had: the gain is not written, so nothing is granted silently.
    The user asks for it, if they want it, on the capability card.
    """
    out = copy_json_document(spec)
    servers = out.get("mcpServers")
    servers = servers if isinstance(servers, dict) else {}
    for token in tokens:
        kind, ref = token[0], token[1]
        if kind in ("server", "transport"):
            if isinstance(servers.get(ref), dict) and not mcp_entry_is_muted(servers[ref]):
                servers.pop(ref)
            for key in ("tools", "allowedTools"):
                _without(out, key, lambda r, s=ref: _ref_server(r) == s)
        elif kind == "approve":
            server, _, tool = ref[1:].partition("/")
            entry = servers.get(server)
            if isinstance(entry, dict) and "autoApprove" in entry:
                _without(entry, "autoApprove", lambda t, x=tool: t == x)
            _without(out, "allowedTools", lambda r, x=ref: r == x)
        elif kind == "allow":
            _without(out, "allowedTools", lambda r, x=ref: r == x)
        elif kind == "tool":
            _without(out, "tools", lambda r, x=ref: r == x)
        elif kind in ("resources", "skills"):
            _without(out, kind, lambda r, x=ref: r == x)
    return out


def plan_move(
    name: str, base: dict[str, Any], source: dict[str, Any]
) -> tuple[dict[str, Any], Differences, set[tuple[str, ...]]]:
    """The file crewmate *name* gets, how its worker then differs, and what was withheld.

    :func:`migration_file`, then made never to loosen: a server the old agent
    switched off is written switched off, and a grant the worker would gain is
    taken out (returned as *withheld*, for the user to ask for on a card). What
    is left in :meth:`Differences.loosening` keeps the crewmate where it is.
    """
    planned = migration_file(name, base, source)
    diff = differences(base, source, planned)
    if diff.relaunched:
        servers = planned.setdefault("mcpServers", {})
        for server in diff.relaunched:
            servers[server] = {"disabled": True}
        diff = differences(base, source, planned)
    withheld = set(diff.gained)
    if withheld:
        planned = _strip_grants(planned, withheld)
        diff = differences(base, source, planned)
        withheld -= diff.gained
    return planned, diff, withheld


def dropped_restrictions(
    base: dict[str, Any], source: dict[str, Any], merged: dict[str, Any]
) -> list[str]:
    """Each restriction *source* states that the worker *merged* would not keep.

    The upgrade migration carries every one it can (:func:`carried_policy`) and
    holds the rest (``mate_held_rules.split_policy``); a crewmate an earlier
    release moved without them gets them back at startup
    (``mate_policy_repair``). One phrase per restriction,
    for the notice: a hook by its event and matcher, a ``permissions`` rule by its
    effect and capability, a ``toolsSettings`` entry by its tool.
    """
    out: list[str] = []
    for event, entry in sorted(_hook_entries(source) - _hook_entries(base) - _hook_entries(merged)):
        try:
            matcher = json.loads(entry).get("matcher") if entry.startswith("{") else None
        except ValueError:
            matcher = None
        on = f" on {matcher}" if isinstance(matcher, str) and matcher else ""
        out.append(f"its {event} hook{on}")
    for kind, text in sorted(_restrictions(source) - _restrictions(merged)):
        value = json.loads(text)
        if kind == "toolsSettings":
            for key in sorted(value) if isinstance(value, dict) else ():
                out.append(f"its toolsSettings for {key}")
            continue
        rule = value if isinstance(value, dict) else {}
        effect = str(rule.get("effect") or "deny")
        capability = str(rule.get("capability") or "every tool")
        match = ", ".join(_strings(rule.get("match")))
        out.append(
            f"its permissions rule to {effect} {capability}" + (f" ({match})" if match else "")
        )
    return out


def _loosening_besides_restrictions(diff: Differences) -> str:
    """:meth:`Differences.loosening` without the restrictions the move carries or holds.

    A hook or ``permissions`` / ``toolsSettings`` restriction is carried into the
    file when it lands exactly, and held otherwise (:func:`carry_restrictions`);
    neither keeps the crewmate where it is. A gain or a switched-off server
    starting still does.
    """
    return dataclasses.replace(diff, hooks_lost=False, limits_lost=set()).loosening()


def change_notice(diff: Differences, withheld: set[tuple[str, ...]]) -> str:
    """The sentence a moved crewmate's notice carries on what changed, ``""`` when nothing."""
    parts = [diff.losses()] if diff.losses() else []
    if withheld:
        parts.append(_describe("it was not given", withheld))
    return "; ".join(parts)


def uncarried_restrictions(source: dict[str, Any]) -> list[str]:
    """The fields of *source*'s restrictions its crewmate's worker would not keep.

    ``hooks``, ``permissions`` and ``toolsSettings`` are layered on exactly
    (``mate_spec_policy.layer_policy``); one that cannot land as written is named
    here (``toolsSettings.<tool>`` for one tool's entry), so the create path and
    the kit copy refuse it. Blocking.
    """
    try:
        base = _worker_base()
    except Exception:  # noqa: BLE001 - fail closed: nothing is carried
        logger.warning("worker base unreadable; refusing any template restriction")
        merged: dict[str, Any] = {}
    else:
        try:
            merged = merge_worker_spec(base, worker_additions(base, source))
        except SpecPolicyUncarried as exc:
            return list(exc.fields)
    lost = {key for key, _ in _restrictions(source) - _restrictions(merged)}
    if _hook_entries(source) - _hook_entries(merged):
        lost.add("hooks")
    return sorted(lost)


def _restrictions(spec: dict[str, Any]) -> set[tuple[str, str]]:
    """Every restriction *spec* states in ``permissions`` or ``toolsSettings``, as keys.

    A permission rule that only allows (``effect: allow`` and no ``exclude``) is a
    grant, compared by the grant checks above, not a restriction; so is a
    ``toolsSettings`` key in :data:`_GRANT_ONLY_SETTINGS`.
    """
    out: set[tuple[str, str]] = set()
    perms = spec.get("permissions")
    rules = perms.get("rules") if isinstance(perms, dict) else None
    for rule in rules if isinstance(rules, list) else []:
        if isinstance(rule, dict) and (rule.get("effect") != "allow" or rule.get("exclude")):
            out.add(("permissions", json.dumps(rule, sort_keys=True)))
    settings = spec.get("toolsSettings")
    if isinstance(settings, dict):
        # One per tool: a worker that keeps a tool's entry keeps its limits,
        # whatever entries it holds for other tools.
        for tool, entry in _limiting_settings(settings).items():
            out.add(("toolsSettings", json.dumps({tool: entry}, sort_keys=True)))
    return out


def migration_file(name: str, base: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """The file crewmate *name* gets: what *source* adds to the worker *base*.

    Only additions and restrictions; a limit on a base server is kept as an
    ``excludedTools`` entry, a base server switched off as ``{"disabled": true}``.
    """
    adds = worker_additions(base, source)
    spec: dict[str, Any] = {"name": name}
    if adds["prompt"]:
        spec["prompt"] = adds["prompt"]
    servers = copy_json_document(adds["mcpServers"])
    spec["mcpServers"] = servers
    spec["tools"] = list(adds["tools"])
    spec["allowedTools"] = list(adds["allowedTools"])
    for key in ("resources", "skills"):
        if adds[key]:
            spec[key] = list(adds[key])
    excluded = list(
        dict.fromkeys(
            [
                *adds["excludedTools"],
                *(r for r in adds["disabledTools"] if r[1:].split("/", 1)[0] not in servers),
            ]
        )
    )
    if excluded:
        spec["excludedTools"] = excluded
    # A whole-server switch-off on a base server is kept as the name and the
    # switch alone; the base's entry keeps its transport and the merge mutes it.
    for server in adds["disabledServers"]:
        servers[server] = {"disabled": True}
    return spec


def _default_template_file(name: str, base: dict[str, Any]) -> dict[str, Any]:
    """The file a crewmate on the conductor gets: the default template's additions.

    The same additions a default-template crewmate gets, through the same
    dry-run; an unreadable template or a failed dry-run gives the empty file.
    """
    from kiro_crew.agent_files import AGENT_FILENAME

    template = AGENT_FILENAME.removesuffix(".json")
    try:
        source = _governed_source(template)
    except MateConfigError as exc:
        logger.info("crewmate migration: %r unreadable for %s: %s", template, name, exc)
        return migration_file(name, base, {})
    planned = migration_file(name, base, source)
    reason = dry_run(base, source, planned)
    if reason:
        logger.info("crewmate migration: %s gets no additions because %s", name, reason)
        return migration_file(name, base, {})
    return planned


def _governed_source(source_agent: str) -> dict[str, Any]:
    from kiro_crew.platform.governance import sanitize_agent_config_governance

    spec = _resolved_source_spec(source_agent)
    try:
        raw = agent_specs.load_agent_spec(source_agents_dir(source_agent), source_agent)
    except agent_specs.AgentSpecUnreadable as exc:
        raise MateConfigError(str(exc)) from exc
    raw_prompt = agent_specs.spec_prompt(raw)
    if not (isinstance(raw_prompt, str) and raw_prompt.strip()):
        # A prompt-less agent resolves to the engine's fallback text, which is
        # not something the agent carried, so it is no addition to the worker.
        spec["prompt"] = ""
    sanitize_agent_config_governance(spec, audit=False)
    return spec


def _tool_offs(spec: dict[str, Any]) -> set[str]:
    """Every tool *spec* takes out: its ``excludedTools`` and its servers' ``disabledTools``."""
    return set(_strings(spec.get("excludedTools"))) | set(
        disabled_tool_refs(spec.get("mcpServers"))
    )


def _fallback_keeping_limits(
    source_agent: str, base: dict[str, Any], fallback: dict[str, Any]
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """The default-template *fallback* made to keep *source_agent*'s readable limits.

    For an agent :func:`_governed_source` refused. One whose spec does not parse
    states no limit, so *fallback* is returned as it is. One that parses (a
    ``file://`` prompt that does not resolve, say) is read raw, and the fallback
    never loosens it: a server it switched off is written switched off, a tool it
    takes out is written into ``excludedTools``, and a grant it never had is
    taken out. Returns the file, why it would still loosen (else ``""``), and the
    raw spec, whose hooks and ``permissions`` / ``toolsSettings`` restrictions the
    caller carries or holds (:func:`carry_restrictions`); ``{}`` when unreadable.
    """
    try:
        raw = agent_specs.load_agent_spec(source_agents_dir(source_agent), source_agent)
    except (agent_specs.AgentSpecUnreadable, OSError):
        return fallback, "", {}
    raw = {**copy_json_document(raw), "prompt": ""}
    planned = copy_json_document(fallback)
    diff = differences(base, raw, planned)
    if diff.relaunched:
        servers = planned.setdefault("mcpServers", {})
        for server in diff.relaunched:
            servers[server] = {"disabled": True}
    offs = _tool_offs(raw)
    if offs:
        planned["excludedTools"] = list(
            dict.fromkeys([*_strings(planned.get("excludedTools")), *sorted(offs)])
        )
    diff = differences(base, raw, planned)
    if diff.gained:
        planned = _strip_grants(planned, diff.gained)
        diff = differences(base, raw, planned)
    merged = merge_worker_spec(base, worker_additions(base, planned))
    reason = _loosening_besides_restrictions(diff)
    kept_off = offs - set(_strings(merged.get("excludedTools")))
    if kept_off:
        reason = "; ".join(
            filter(
                None, [reason, _describe("its worker would run", {("tool", t) for t in kept_off})]
            )
        )
    return planned, reason, raw


def _worker_base() -> dict[str, Any]:
    """The worker's source base with its prompt as literal text.

    Read from the crewmate folder, where Crew generates it
    (``agent_files.MATE_SERVICE_AGENT_FILENAMES``).
    """
    agents_dir = paths_mod.mate_agents_dir()
    base = agent_specs.load_agent_spec(agents_dir, MATE_WORKER_AGENT)
    base = copy_json_document(base)
    base["prompt"] = agent_specs.resolve_prompt(
        base, agent_id=MATE_WORKER_AGENT, agents_dir=agents_dir
    )
    return base


def _write_file(name: str, spec: dict[str, Any]) -> None:
    write_mate_spec(name, spec)


def _read_back(name: str) -> dict[str, Any]:
    """The written file as the worker merge reads it (``resolve_worker_spec``)."""
    mates_dir = paths_mod.mate_agents_dir()
    spec = agent_specs.load_agent_spec(mates_dir, name)
    prompt = agent_specs.spec_prompt(spec)
    if isinstance(prompt, str) and prompt.strip():
        spec["prompt"] = agent_specs.resolve_prompt(spec, agent_id=name, agents_dir=mates_dir)
    else:
        spec["prompt"] = ""
    return spec


def _label(cfg: KiroCrewConfig, name: str) -> str:
    display = getattr(cfg.agents.get(name), "display_name", "") or ""
    return display.strip() if isinstance(display, str) and display.strip() else name


def repair_partial_platform_servers() -> list[str]:
    """Rewrite each crewmate file holding a platform server with no transport.

    Returns the crewmates repaired. Never raises; a bad file is logged and left.
    Each file is read and written under the lock an owner's edit of it takes.
    """
    from kiro_crew.agent import agents_spec_lock
    from kiro_crew.mate_worker import drop_partial_platform_servers

    repaired: list[str] = []
    try:
        files = sorted(paths_mod.mate_agents_dir().glob("*.json"))
    except OSError:
        return repaired
    for path in files:
        name = mate_id_of_file(path)
        if not name or is_mate_service_agent(name):
            # Not a Bot's own file; the generated conductor and worker specs share the folder.
            continue
        try:
            with agents_spec_lock(path.parent):
                spec = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(spec, dict) or not drop_partial_platform_servers(spec):
                    continue
                write_mate_spec(name, spec)
        except (OSError, ValueError, MateConfigError):
            logger.warning("crewmate file %s: platform server entry not repaired", name)
            continue
        repaired.append(name)
        logger.info("crewmate file %s: dropped a platform server entry with no transport", name)
    return repaired


def migrate_existing_crewmates(
    cfg: KiroCrewConfig | None = None, *, work_dir: str = ""
) -> MigrationReport:
    """Run the migration; safe to call on every boot (idempotent). Never raises.

    *work_dir* is accepted for the startup caller's signature and unused: the
    source agent is read from the user-level agents folder, as the create path
    reads it. One gateway of this Kiro home runs it at a time, so one that fails to move a
    crewmate never undoes what another just recorded for it.
    """
    del work_dir
    repair_partial_platform_servers()
    path = paths_mod.mate_agents_dir().parent / "moves.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with platform_compat.open_lock_file(path) as fd, platform_compat.flock_exclusive(fd):
            return _migrate(cfg)
    except OSError:
        logger.warning("crewmate migration: no Bot moved; the next start tries", exc_info=True)
        # A Bot an earlier release moved still gets its limits back before its chat opens.
        _repair_moved(cfg)
        return MigrationReport()


def _repair_moved(cfg: KiroCrewConfig | None) -> None:
    """The repairs of the Bots an earlier start moved.

    *cfg* may be from before a wait for the lock of the moves, and a Bot made again since has
    another row: repaired by the old one, it would get the old Bot's limits or lose its own.
    So the config is read again, and a Bot whose row changed, or every Bot when it cannot be
    read, is left as it is for the next start.
    """
    from kiro_crew.config.unparsed import read_as_defaults
    from kiro_crew.mate_held_rescope import rescope_held_limits
    from kiro_crew.mate_mount_repair import restore_withheld_mounts
    from kiro_crew.mate_policy_repair import restore_dropped_policy

    try:
        now = copy.copy(KiroCrewConfig.load())
    except Exception:  # noqa: BLE001 - best effort; the next start tries again
        logger.warning("crewmate migration: no Bot repaired; the next start tries", exc_info=True)
        return
    if read_as_defaults(now):
        logger.warning("crewmate migration: no Bot repaired; a config file could not be read")
        return
    was = now.agents if cfg is None else cfg.agents
    changed = {n for n in {*was, *now.agents} if _row(was.get(n)) != _row(now.agents.get(n))}
    now.agents = {n: b for n, b in now.agents.items() if n not in changed}
    restore_withheld_mounts(now)
    restore_dropped_policy(now)
    rescope_held_limits(skip=changed)


def _migrate(cfg: KiroCrewConfig | None) -> MigrationReport:
    """:func:`migrate_existing_crewmates` under its lock."""
    report = MigrationReport()
    # First, so the repairs below read a Bot whose move an earlier start could not record.
    finish_moves(cfg)
    # Before the moves, so only a Bot an earlier start moved is read.
    _repair_moved(cfg)
    try:
        cfg = cfg or KiroCrewConfig.load()
        paths_mod.mate_agents_dir().mkdir(parents=True, exist_ok=True)
        # Each row asks which spec declares a name, so one block reads each spec once. The
        # scan alone: a move below grants tools by governance answers it must read fresh.
        with one_build():
            to_mint = _mint_candidates(cfg)
            candidates = _candidates(cfg, to_mint)
        # *cfg* may be from before another gateway's pass, which this one waited for.
        now = KiroCrewConfig.load().agents
        for name in [n for n in candidates if _row(now.get(n)) != _row(cfg.agents.get(n))]:
            del candidates[name]
        if not candidates:
            report.threads_repointed = repoint_moved_threads()
            return report
        base = _worker_base()
    except LedgerUnreadable as exc:
        # Kept as it is, so the owner can fix it; nothing moves until then.
        logger.warning(
            "crewmate migration: %s; no crewmate moves until it is fixed or removed", exc
        )
        return report
    except Exception:
        logger.warning(
            "crewmate migration: could not read the crewmates or the worker base", exc_info=True
        )
        return report

    verified: list[str] = []
    unchanged: set[str] = set()
    #: Crewmate -> the private copy of its own that shadows its file and the digest of
    #: what its move is planned from; retired with it (owner decision, docs/decisions).
    retire: dict[str, tuple[Any, str]] = {}
    #: Per crewmate moved with a difference, the sentence its notice names.
    changes: dict[str, str] = {}
    #: Per crewmate, the restrictions its worker could not carry exactly.
    held: dict[str, list[dict[str, str]]] = {}
    #: Per crewmate carried, the names it gave hooks (``mate_restriction_carry.NAMES_KEY``).
    rows: dict[str, list[dict[str, str]]] = {}
    #: Per crewmate, the ``member_id`` its held restrictions and hook names are recorded under.
    held_as: dict[str, str] = {}
    for name, source in candidates.items():
        label = _label(cfg, name)
        agent = source or _DEFAULT_TEMPLATE
        if source == MATE_CONDUCTOR_AGENT:
            # Bound to the conductor already (the first crewmate a fresh install
            # creates): its chat runs where it will keep running, so it owes no
            # upgrade notice and has no kit to record. Its file is seeded from
            # the default template, exactly as a crewmate created on that
            # template is, so its worker carries the same user-level servers.
            unchanged.add(name)
            try:
                _write_file(name, _default_template_file(name, base))
            except MateConfigError as exc:
                report.copy_failed[name] = str(exc)
                logger.warning("crewmate migration: %s's file was not written: %s", label, exc)
                continue
            verified.append(name)
            continue
        # A hit is kept for the pass; only a miss is looked up again below, as a
        # spec another process held open may be readable by then. A crewmate on
        # its own file is a candidate only because ``_candidates`` found it shadowed.
        on_own_file = source == name and has_mate_config(name)
        shadowed = on_own_file or _shadowed_by_user_agent(name)
        shadow = _crew_owned_shadow(cfg, name) if shadowed else None
        if shadow is not None:
            # The shadowing spec is this crewmate's own private copy, which Kiro
            # Crew wrote: it moves, and the copy is retired right after its repoint.
            try:
                retire[name] = (shadow, _spec_digest(shadow))
            except OSError as exc:
                report.copy_failed[name] = str(exc)
                logger.warning("crewmate migration: %s's private copy was not read: %s", label, exc)
                continue
        elif shadowed or _shadowed_by_user_agent(name):
            # A user-level agent Kiro Crew does not own carries the crewmate's id,
            # so a file under that id would never be read: resolution prefers the
            # user level. Kept where it is, said once; that spec is never written.
            report.dry_run_failed[name] = (
                "its id is also the name of a user-level agent, so its own file would "
                "never be read; rename that agent or the crewmate to move it. While that "
                "agent grants tools the governance ceiling denies, a kiro-cli session on "
                "it is refused"
            )
            logger.warning(
                "crewmate migration: %s stays on %r because %s",
                label,
                source,
                report.dry_run_failed[name],
            )
            continue
        try:
            old = _governed_source(source or _DEFAULT_TEMPLATE)
        except MateConfigError as exc:
            # Moved anyway (owner decision, docs/decisions): its worker starts from
            # the default template, as a fresh create's does, and its user is told.
            logger.info("crewmate migration: %s's agent %r unreadable: %s", label, source, exc)
            fallback, kept_limit, raw = _fallback_keeping_limits(
                source or _DEFAULT_TEMPLATE, base, _default_template_file(name, base)
            )
            if kept_limit:
                # Its spec parses (only its prompt did not resolve) and states a
                # limit the fallback would not keep: moving would loosen it.
                report.dry_run_failed[name] = kept_limit
                logger.warning(
                    "crewmate migration: %s stays on %r because %s", label, source, kept_limit
                )
                continue
            # Its held limits are recorded just before its repoint, once this
            # start has written and proven the file it moves onto.
            fallback, held[name], rows[name] = carry_restrictions(
                cfg, base, name, raw, fallback, agent
            )
            try:
                _write_file(name, fallback)
                _read_back(name)
            except (MateConfigError, agent_specs.AgentSpecUnreadable) as write_exc:
                report.copy_failed[name] = str(write_exc)
                logger.warning(
                    "crewmate migration: %s's file was not written: %s", label, write_exc
                )
                continue
            report.moved_from_default.append(name)
            changes[name] = (
                f"the agent it ran on ({source or _DEFAULT_TEMPLATE}) could not be read, so its worker starts "
                "from the default template and nothing that agent added was carried over"
            )
            verified.append(name)
            continue
        planned, diff, withheld = plan_move(name, base, old)
        # A hook or a ``permissions`` / ``toolsSettings`` restriction is carried
        # when it lands exactly and held for a person otherwise (never written in
        # a form that stops the worker); a gain or a relaunched server still keeps it.
        reason = _loosening_besides_restrictions(diff)
        if reason:
            report.dry_run_failed[name] = reason
            logger.warning("crewmate migration: %s stays on %r because %s", label, source, reason)
            continue
        planned, held[name], rows[name] = carry_restrictions(cfg, base, name, old, planned, agent)
        try:
            _write_file(name, planned)
            written = _read_back(name)
            diff = differences(base, old, written)
            reason = _loosening_besides_restrictions(diff)
        except (MateConfigError, agent_specs.AgentSpecUnreadable) as exc:
            report.copy_failed[name] = str(exc)
            logger.warning("crewmate migration: %s's file was not written: %s", label, exc)
            continue
        if reason:
            report.dry_run_failed[name] = reason
            logger.warning(
                "crewmate migration: %s stays on %r because its written file %s",
                label,
                source,
                reason,
            )
            continue
        change = change_notice(diff, withheld)
        if change:
            # Moved anyway (owner decision, docs/decisions): a loss is told once, a gain
            # was not written and waits for the user's card.
            changes[name] = change
            logger.warning("crewmate migration: %s moves from %r; %s", label, source, change)
        verified.append(name)

    for name in verified:
        if name in to_mint:
            # Its memory moved to a store of its own. A conversation from before the
            # move keeps the template and store its own record names, so the user is
            # told to start a new chat; a kiro-cli start on that template is still
            # checked against the ceiling (``moved_from_agents``).
            changes[name] = "; ".join(
                filter(
                    None,
                    [
                        "it now keeps its own memory, so its earlier chat stays as it was "
                        "and a new chat starts on its conductor",
                        changes.get(name, ""),
                    ],
                )
            )

    # Pointers move only once every candidate above has been written and proven.
    for name in verified:
        binding = cfg.agents.get(name)
        # The agent its earlier threads ran on: an empty ``kiro_agent`` ran on the
        # default template. ``candidates[name]`` stays the compare-and-set value.
        source = "" if name in unchanged else (candidates[name] or _DEFAULT_TEMPLATE)
        if name in unchanged:
            how = "already on the conductor"
        elif name in changes:
            how = "moved; " + changes[name]
        else:
            how = "moved; its worker grants what its old agent did"
        entry = {"from": source, "reason": how}
        left: dict[str, str] | None = None
        try:

            def _before_repoint(
                name: str = name, source: str = source, entry: dict[str, str] = entry
            ) -> None:
                entry["member_id"] = member_id = (
                    getattr(cfg.agents.get(name), "member_id", "") or ""
                )
                if name in rows:
                    # Under the identity this move just gave the row, before it is
                    # published, so its sessions find its held limits and hook names.
                    held_as[name] = member_id
                    record_carry(name, member_id, held.get(name) or None, rows[name])
                # The intent, before the binding moves: the thread pass and the record are
                # owed. After the limits, since an unfinished entry means they are recorded.
                _record_migrated(name, source, moved=False, unfinished=entry)

            if name in to_mint:
                # Only now that its file is written and proven, and in the same
                # publish as its repoint: a row that stays keeps the memory it had.
                _move_with_identity(cfg, name, source=candidates[name], before=_before_repoint)
            else:
                _before_repoint()
                _repoint(
                    name,
                    source=candidates[name],
                    store=binding.memory_store if binding is not None else None,
                )
            if name in retire:
                # Until here the crewmate runs on its private copy, as it did before.
                left = None if _retire_shadow(cfg, name, *retire[name], entry) else entry
        except Exception as exc:
            # With its private copy gone (another gateway's move of it landed first) it runs on
            # its own file all the same, so its limits and what is left to do stay.
            stays = name not in retire or os.path.exists(retire[name][0])
            if stays and _abandon_move(name):
                _drop_hold(name, held_as.get(name))
            report.repoint_failed[name] = str(exc)
            logger.warning("crewmate migration: repoint failed for %s: %s", _label(cfg, name), exc)
            continue
        report.migrated.append(name)
        if name in to_mint:
            report.identities_minted.append(name)
        if name in changes and name not in report.moved_from_default:
            report.moved_with_changes[name] = changes[name]
        from kiro_crew.mate_upgrade_notice import clear_kept_owed, mark_notice_owed

        # A moved crewmate owes no "left as it was" notice from any earlier start.
        clear_kept_owed(name)
        if name not in unchanged:
            mark_notice_owed(name, changes.get(name, ""))
        if held.get(name):
            from kiro_crew.mate_held_rules import owe_held_notice
            from kiro_crew.mate_restriction_carry import worker_on_kiro_cli

            owe_held_notice(name, held[name], kiro_cli=worker_on_kiro_cli(cfg, name))
        try:
            _record_done(name, entry, left)
        except (OSError, LedgerUnreadable):
            # It runs on its own file, so it is not a candidate again; the next start
            # records it (``finish_moves``).
            logger.warning("crewmate migration: %s not recorded as moved", name, exc_info=True)

    if report.migrated:
        logger.info(
            "crewmate migration: moved %d crewmate(s) onto their worker: %s",
            len(report.migrated),
            ", ".join(sorted(_label(cfg, n) for n in report.migrated)),
        )
    # After the repoints, so a thread moves only with a crewmate that moved.
    report.threads_repointed = repoint_moved_threads()
    _tell_kept(report)
    return report


def _tell_kept(report: MigrationReport) -> None:
    """Owe each crewmate the pass left where it was one notice naming why.

    The dry-run reasons are written for a reader; the other failures are not, so
    they get a plain cause. The notice is claimed once, so a crewmate still left
    behind at a later start is not told again.
    """
    from kiro_crew.mate_upgrade_notice import mark_kept_owed

    kept = dict(report.dry_run_failed)
    for name in report.skipped_no_source:
        kept.setdefault(name, "the agent it runs on could not be read")
    for name in report.copy_failed:
        kept.setdefault(name, "its own settings file could not be written")
    for name in report.repoint_failed:
        kept.setdefault(name, "its settings could not be switched over")
    for name, reason in kept.items():
        mark_kept_owed(name, reason)


def _repoint(name: str, *, source: str, store: str | None) -> None:
    """Flip *name*'s ``kiro_agent`` from *source* to its own id, under the config lock.

    The create path's write, compare-and-set on ``kiro_agent`` == *source* and the
    store *store*, so a change made meanwhile wins and the crewmate waits a pass.
    """
    from kiro_crew.memory_stores import persist_member_config

    cfg = KiroCrewConfig.load()
    binding = cfg.agents.get(name)
    if binding is None:
        raise MateConfigError(f"{name!r} is no longer a configured agent")
    binding.kiro_agent = name
    persist_member_config(
        cfg,
        name,
        expected_store=store,
        expected_values={"kiro_agent": source},
        changed_fields={"kiro_agent"},
    )
