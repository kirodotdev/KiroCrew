"""Kiro Crew's own agent config (``kirocrew.json``), where app MCP servers are written.

Its path, the file lock every reader and writer takes (``_mcp_lock``), the unlocked
reads and writes made under that lock, the guard that serializes a writer against
backend health transitions (``_health_reconcile_guard``), the one read-change-write every
app writer goes through (``_change_mcp_json``), and the block that makes it one write for
a pass over every app (``one_agent_config_write``).

Part of the ``kiro_crew.apps.bridges`` family: callers and tests reach every name here
as ``kiro_crew.apps.bridges.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from kiro_crew import platform_compat
from kiro_crew.apps.bridges_sources import _kiro_agents_dir
from kiro_crew.atomic_write import atomic_write
from kiro_crew.user_json import loads_mcp_config

logger = logging.getLogger("kiro_crew.apps.bridges")


# ---------------------------------------------------------------------------
# MCP server registration
# ---------------------------------------------------------------------------


# App MCP servers are written to Kiro Crew's OWN agent config, not to the shared
# ~/.kiro/settings/mcp.json. That shared file is read by everything else living
# under ~/.kiro — Kiro IDE and any other kiro-cli agent — so registering an app's
# tools there leaks them into surfaces that never installed the app (and a dead
# HTTP entry there breaks EVERY kiro session, see the boot-reconcile warning in
# backend_runtime/startup.py). Kiro Crew sessions read only the agent config
# (``includeMcpJson`` pinned False in agent.py), so this is both sufficient and
# correctly scoped.
def _mcp_json_path() -> Path:
    """Kiro Crew's own agent config. A function, not an import-time constant:
    the path must track the live data home, and freezing it at import would
    write to the real ``~/.kiro`` from an isolated run. Goes through
    :func:`_kiro_agents_dir` so the module-level override honoured by every
    other agent-dir caller applies here too."""
    return _kiro_agents_dir() / "kirocrew.json"


@contextmanager
def _mcp_lock(*, exclusive: bool = True, target: Optional[Path] = None) -> Iterator[None]:
    """Acquire a lock on an mcp/config file for the duration of the block.

    Uses a single ``.lock`` sidecar file for both shared and exclusive
    locks so that readers and writers coordinate properly. ``target`` selects
    WHICH file's sidecar to lock (default: Kiro Crew's own agent config); pass the
    legacy shared ``mcp.json`` so its read-modify-write serializes against any
    other writer of THAT file, which sits under a different sidecar.

    Both failure modes are REPORTED here before they propagate, mirroring
    :func:`kiro_crew.agent.agents_spec_lock` — this sidecar's neighbour in
    ``~/.kiro/agents`` — because the callers that catch this treat it as
    best-effort work at a level no operator reads:
    :func:`registered_app_mcp_servers` returns ``{}`` on ANY exception and logs
    nothing at all, and the boot path reaches here through
    ``agent._install_worker_agent``, whose failure is caught at
    ``logger.debug``. Without a report at a visible level a gateway that skipped
    its agent-config write reads in the log exactly like one that completed it,
    which is the silence reported in GH-11474. An unwritable lock path (a
    read-only ``~/.kiro/agents`` mount) refuses when the sidecar is opened,
    BEFORE any lock is attempted; ``platform_compat.file_lock`` bounds the
    acquire itself, so neither failure mode can present as a hang.
    """
    base = target if target is not None else _mcp_json_path()
    lock_path = base.with_suffix(".lock")
    with ExitStack() as stack:
        try:
            base.parent.mkdir(parents=True, exist_ok=True)
            # ONE create-or-open syscall instead of touch() + open("r+"): it
            # never truncates, it keeps the fd WRITABLE — Windows
            # msvcrt.locking fails EACCES on a read-only handle, which
            # file_lock would swallow, silently degrading this to a no-op and
            # letting concurrent writers race the atomic mcp.json rename — and
            # it leaves the unwritable-path refusal ONE place to be reported
            # from rather than two. See platform_compat.open_lock_file.
            fd = stack.enter_context(platform_compat.open_lock_file(lock_path))
        except OSError as exc:
            # Naming the path AND the errno is the point: "Read-only file
            # system" on this specific path is what tells the operator what to
            # change, and it is not something retrying can recover.
            #
            # The KIRO_HOME remedy is true only for the DEFAULT sidecar. An
            # explicit ``target`` -- the legacy shared ``mcp.json`` -- resolves
            # from a fixed ``Path.home()`` that ignores KIRO_HOME, so moving it
            # cannot move that lock, and printing the remedy there would send an
            # operator to a setting that changes nothing. Naming the config the
            # lock guards is what stays true for both.
            remedy = (
                " Point KIRO_HOME at a writable directory if the filesystem is read-only."
                if target is None
                else ""
            )
            logger.warning(
                "cannot open the mcp config lock %s (%s) -- writes to %s cannot be "
                "serialized, so this update is being skipped.%s",
                lock_path,
                exc.strerror or exc,
                base,
                remedy,
            )
            raise
        # ``enter_context`` rather than a ``with`` around the yield, so the
        # ``except`` below covers the ACQUIRE ALONE. A caller-body OSError (an
        # atomic mcp.json write hitting ENOSPC, a legacy scrub hitting EACCES)
        # reaches the same handler if the yield sits inside it, and would then
        # be logged as a lock problem — sending an operator after a stuck holder
        # while the real fault is the disk or the permission.
        try:
            stack.enter_context(platform_compat.file_lock(fd, exclusive=exclusive))
        except OSError as exc:
            # A stuck holder calls for a DIFFERENT operator action (find the
            # process still holding it) than an unwritable path, so this must
            # not carry the same remedy as above. No BlockingIOError case: this
            # acquire is always a WAITING one, so a refusal here is the bounded
            # ceiling and never a caller's own "do not wait" choice. A future
            # caller that wants ``wait=False`` has to separate the two, the way
            # ``agent.agents_spec_lock`` does.
            logger.warning("agent-config lock %s: %s", lock_path, exc)
            raise
        yield


def _read_mcp_json_unlocked(*, strict: bool = False) -> dict[str, Any]:
    """Read mcp.json without acquiring a lock (caller must hold lock).

    ``strict`` is for read-MODIFY-write callers: an existing-but-unreadable
    config must NOT be treated as empty and overwritten — that drops the agent's
    entire configuration (tools, allowedTools, prompt, every other server). With
    ``strict=True`` a parse/OS error on a PRESENT file propagates so the writer
    aborts without persisting; a genuinely MISSING file is still an empty map.
    Read-only callers keep the lenient default (degrade to ``{}``).
    """
    if not _mcp_json_path().is_file():
        return {}
    try:
        return loads_mcp_config(_mcp_json_path().read_text(encoding="utf-8"), blank_ok=True)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        if strict:
            raise
        logger.warning("Failed to read mcp.json: %s", exc)
        return {}


def _write_mcp_json_unlocked(data: dict[str, Any], *, removal: bool = False) -> bool:
    """Write mcp.json without acquiring a lock (caller must hold lock).

    Returns ``False`` when the shared-home guard declined the write. A file that holds
    these bytes already stays: a new inode for the same content would make every reader
    keyed on the file read it again, and would undo the owner-only mode the agent rebuild
    gave it. ``kirocrew.json`` is the shared agent spec,
    and the app register, deregister and prune paths all reach it here on every
    boot reconcile, on any data home. Every path asks
    ``agent._declined_foreign_spec_removal``: a shared directory owned by another
    home is left untouched and the caller registers nothing; unreadable provenance
    raises so the lifecycle path reports the operation as unlanded and retries.
    A default-home instance and ``isolated_agents_dir`` write as before. Asked under
    ``_mcp_lock``, which the rebuild also holds for this file, so the provenance it
    reads cannot change between the decision and the write. A first write to the
    shared directory from a relocated home also emits the existing ``kirocrew-core``
    managed entry. Its ``KIROCREW_HOME`` pin lets later app writes prove that the
    relocated home created the file.
    """
    path = _mcp_json_path()
    # Deferred: the agent facade imports config.loader and the bridges family is
    # imported during the backend's boot path (same shape as bridges_agents).
    from kiro_crew import agent as _agent
    from kiro_crew.host_import_ledger import crew_write_on_record, rewrite_spec
    from kiro_crew.unchanged_file import already_written

    if _agent._declined_foreign_spec_removal(path, write=not removal):
        return False
    if not path.exists():
        if _agent._new_shared_spec_needs_owner_pin(path.parent):
            provenance = _agent.managed_mcp_spec_entry("kirocrew-core")
            if provenance is None:
                # Without the pin the new file would carry no owner, and this
                # home could never change it again.
                logger.warning(
                    "Not creating %s: the kirocrew-core entry that marks this home "
                    "as its owner could not be resolved",
                    path,
                )
                raise OSError(
                    f"cannot resolve the owner pin for {path.parent}; app entries were left in place"
                )
            data.setdefault("mcpServers", {})["kirocrew-core"] = provenance
    payload = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    hooks = data.get("hooks")
    if already_written(path, payload) and crew_write_on_record(path, hooks, payload):
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    rewrite_spec(path, hooks, payload=payload, write=lambda: write_owner_only(path, payload))
    return True


def write_owner_only(path: Path, payload: bytes) -> None:
    """Replace the agent spec at *path* by *payload*, owner-only.

    The spec carries MCP credentials, and outside the data home ``atomic_write``'s
    default is the umask mode (0644). The mode rule is the spec rebuild's
    (``agent_parts/spec_files._atomic_json_write``): on POSIX an existing file keeps
    its owner bits and loses every group/other bit, a new one is 0600; on Windows the
    temp file gets an owner-only DACL before any content is written. Also used by
    ``kirocrew doctor``'s MCP Tools auto-fix, which rewrites the same file.
    """
    if not platform_compat.IS_POSIX:
        atomic_write(path, payload, restrict_to_owner=True)
        return
    try:
        mode = path.stat().st_mode & 0o700
    except FileNotFoundError:
        mode = 0o600
    atomic_write(path, payload, mode=mode)


#: One app writer's change to the agent config: it edits the dict it is given and answers
#: whether that is to be written. It may be applied again, to a newer file, so it depends
#: on nothing an earlier application did.
_McpChange = Callable[[dict[str, Any]], bool]


class _AgentConfigInHand:
    """The agent config as one pass has it: the file it read, with every change so far."""

    def __init__(self) -> None:
        self._data: dict[str, Any] | None = None
        self._read_as: tuple[int, ...] | None = None
        self._changes: list[tuple[_McpChange, bool]] = []
        self._write = False
        #: Whether the shared-home guard declines this pass, asked once per kind of change
        #: (whether it only removes).
        self._declined: dict[bool, bool] = {}

    def data(self) -> dict[str, Any]:
        """The config with the changes made so far; a present file that is unreadable raises."""
        if self._data is None:
            from kiro_crew.build_reuse import file_identity

            # Before the read, so a write landing during it shows at the commit.
            self._read_as = file_identity(_mcp_json_path())
            self._data = _read_mcp_json_unlocked(strict=True)
        return self._data

    def apply(self, change: _McpChange, *, removal: bool) -> bool:
        """Make *change*; one that raises leaves the config as it was.

        ``False`` when it is to be written and the shared-home guard declines this
        instance: the config stays as it was then too.
        """
        data, write = _changed(self.data(), change)
        if write and self._is_foreign(removal=removal):
            return False
        self._data = data
        self._changes.append((change, removal))
        self._write = self._write or write
        return True

    def _is_foreign(self, *, removal: bool) -> bool:
        """Whether another data home owns the file, for the answers given before the commit.

        :func:`_write_mcp_json_unlocked` asks again under the lock it writes under.
        """
        if removal not in self._declined:
            from kiro_crew import agent as _agent

            self._declined[removal] = _agent._declined_foreign_spec_removal(
                _mcp_json_path(), write=not removal
            )
        return self._declined[removal]

    def commit(self) -> None:
        """Write the changed config once. The caller holds the guard and the file's lock.

        A file another process wrote since it was read is read again, and every change is
        made to that one, as each would have been made on its own.
        """
        from kiro_crew.build_reuse import file_identity

        if self._data is None:
            return
        if file_identity(_mcp_json_path()) != self._read_as:
            data = _read_mcp_json_unlocked(strict=True)
            self._write = False
            for change, _removal in self._changes:
                data, write = _changed(data, change)
                self._write = self._write or write
            self._data = data
        if self._write:
            _write_mcp_json_unlocked(
                self._data, removal=all(removal for _change, removal in self._changes)
            )


def _changed(data: dict[str, Any], change: _McpChange) -> tuple[dict[str, Any], bool]:
    """*data* with *change* made to a copy of it, and whether the change is to be written.

    The copy goes as deep as a change edits: the top level and the map of servers.
    """
    edited = dict(data)
    servers = edited.get("mcpServers")
    if isinstance(servers, dict):
        edited["mcpServers"] = dict(servers)
    write = change(edited)
    return edited, write


_in_hand = threading.local()


@contextmanager
def one_agent_config_write() -> Iterator[None]:
    """Make every change this thread makes to the agent config in the block in one write.

    For the start's pass over every app: each app's registration or withdrawal reads the
    whole file, which holds every app's servers, so on its own each would read and rewrite
    it once per app. In the block the first change reads it, each reader on this thread
    sees the changes made so far, and the file is written once, at the end, when a byte of
    it differs. The write happens also when the pass raised, as its changes would have
    been written by then. A failed write raises: nothing the pass did to the file landed.
    """
    if getattr(_in_hand, "config", None) is not None:
        yield
        return
    config = _in_hand.config = _AgentConfigInHand()
    try:
        yield
    finally:
        _in_hand.config = None
        with _health_reconcile_guard(), _mcp_lock():
            config.commit()


def _change_mcp_json(change: _McpChange, *, removal: bool = False) -> bool:
    """Read the agent config, make *change* and write it back when *change* asks for it.

    ``False`` when the write was declined because another data home owns the file: nothing
    landed. *removal* says that *change* only takes entries out.

    One critical section: the reconcile guard OUTSIDE ``_mcp_lock``, the order fixed
    everywhere, so a health transition and a lifecycle registration never deadlock against
    each other. A present file that cannot be read raises and nothing is written.
    """
    config = getattr(_in_hand, "config", None)
    if config is not None:
        return config.apply(change, removal=removal)
    with _health_reconcile_guard(), _mcp_lock():
        data = _read_mcp_json_unlocked(strict=True)
        return not change(data) or _write_mcp_json_unlocked(data, removal=removal)


def _sync_app_tool_refs(data: dict[str, Any], app_name: str) -> None:
    """Make ``tools`` expose exactly the ``{app_name}:*`` servers declared in ``data``.

    kiro-cli connects every server in ``mcpServers`` but gives the agent tools only from
    the servers ``tools`` references. The agent rebuild adds that ``@{app}:{server}`` ref
    (``agent_materialization/mcp_sources.py``); the lifecycle writers here must do the
    same, or an app enabled after the last rebuild has its server running in the main
    agent with none of its tools callable until the next rebuild. A ref whose server this
    write removed goes too, so ``tools`` never names a server that is gone. Refs of other
    apps and of the owner's own servers are left alone. Mutates ``data`` in place; the
    caller holds ``_mcp_lock`` and writes the file.
    """
    servers = data.get("mcpServers")
    servers = servers if isinstance(servers, dict) else {}
    prefix = f"@{app_name}:"
    present = [f"@{k}" for k in servers if k.startswith(f"{app_name}:")]
    tools = data.get("tools")
    tools = list(tools) if isinstance(tools, list) else []
    kept = [t for t in tools if not (isinstance(t, str) and t.startswith(prefix)) or t in present]
    for ref in present:
        if ref not in kept:
            kept.append(ref)
    if kept != tools:
        data["tools"] = kept


def _read_mcp_json() -> dict[str, Any]:
    """Read mcp.json with a shared lock, or as the pass this thread is in has it."""
    config = getattr(_in_hand, "config", None)
    if config is not None:
        return config.data()
    with _mcp_lock(exclusive=False):
        return _read_mcp_json_unlocked()


def _health_reconcile_guard() -> Any:
    """Serialize this writer against backend health transitions.

    An app's mcp.json entries and its materialized agent configs are written by two
    independent families: the lifecycle paths here (enable, update, boot reconcile) and
    the backend's health watch. Without a shared lock the two can interleave their
    decisions — each doing a correct read-modify-write, with the STALE one landing last.

    Deferred import: backend imports this module in its boot path, so resolving the lock
    at call time is what keeps the bridges <-> backend cycle from closing at import.
    """
    from kiro_crew.apps.backend import health_reconcile_lock

    return health_reconcile_lock()
