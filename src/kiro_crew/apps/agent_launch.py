"""The Crew-owned launch copy a palette-opened app agent runs under on kiro-cli.

kiro-cli takes its agent as a NAME (``--agent <name>``, ``session/set_mode``) and
resolves that name against the session's checkout before ``~/.kiro/agents``, by
declared ``name`` or by filename stem. The app's own spec is registered as
``~/.kiro/agents/<app>--<agent>.json`` but declares the bare ``name: <agent>``, so
handing kiro-cli the bare name lets a checkout's same-named spec win, including one
written after every check ran.

So a session a palette command opened for its app's own agent does not launch the
bare name on kiro-cli. Before each turn the app's registered file -- that one file,
read by its path, never looked up by name -- is copied to
``~/.kiro/agents/kirocrew-app-launch-<app tag>-<agent tag>.json`` with ``name`` set
to the same reserved name, and kiro-cli is asked for that name -- on ``--agent``
and in ``session/set_mode`` only (the Kiro runtime's ``launch_agent``). The session's
agent stays the bare name every gate, profile, audit row and hook reads. The
ownership proof (the registered file declares the agent) runs on the read that
produces the copy, so kiro-cli is only ever asked for a name Crew writes.

kiro-cli looks a name up in ``<process cwd>/.kiro/agents`` before
``~/.kiro/agents``, and it takes its project agents from its PROCESS working
directory, not the ACP session's. So the kiro-cli process that runs a launch copy
is started in :func:`launch_process_cwd`, an empty directory under the data home.
On Linux the sandbox seals it read-only and Crew's launcher enters it after the seals
(``acp.launch.process_directory``); on macOS and Windows it is as protected as
``~/.kiro/agents`` itself. No checkout's ``.kiro/agents`` is ever read for the name,
however late a writer acts; the session's own cwd is still the checkout, where its
tools, ``file://`` resources and ``AGENTS.md`` resolve. The paths kiro-cli reports
against its process directory are mapped back to the session's
(:func:`map_process_cwd_paths`), and Crew's own reads of the spec take the copy by its
path (:func:`read_launch_copy`). Agent-by-path in kiro-cli would retire the
directory. An app agent may not take the ``kirocrew-app-launch-*`` prefix
(``apps.manager``), so no app's own spec shares a copy's name. A file
already at the copy's path that does not carry :data:`OWNER_MARKER` is somebody
else's and is never overwritten, and a second user-level spec declaring the
reserved name refuses the turn.

The copy is the registered spec's native skill view, as every Kiro launch runs
(``acp.skill_projection.project_agent_view``, reached through
``agent_sdk.drivers.acp.native_skill_view``): ``skill://`` resources are dropped
and the agent's skills are served through ``kirocrew-core``'s ``skill_search``,
scoped to the registered file (:func:`registered_spec_path`). Past that only
``name`` and ``description`` change: every grant, tool, server, hook and prompt is
the app's own, so permission and trust behave exactly as they do for the
registered spec. Discovery leaves the copies out of every roster
(``agent_discovery.list_agents``). The app's deregistration, and an update that
drops an agent from its manifest, remove them (:func:`remove_app_agent_launches`).
The name is fixed per home, app and agent, and the file is rewritten only when its
content changed, so concurrent sessions of one app agent share one copy.

KAS takes no agent name, so it gets no copy. Its projection of a session bound to an
app's own agent (:func:`bind_session_app_agent`) reads the registered file by its path
instead of resolving the name (:func:`read_bound_app_spec`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import threading
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from kiro_crew.agent_spec_format import APP_AGENT_LAUNCH_PREFIX
from kiro_crew.security.paths_resolver import _expanded_spellings

logger = logging.getLogger(__name__)

#: Opening of every launch copy's ``description``: how this module tells its own
#: file from a user's. ``description`` is a first-class kiro-cli spec field, so it
#: survives ``deny_unknown_fields`` where a custom key would not.
OWNER_MARKER = "Kiro Crew app agent launch copy"

#: Hex digits of the app tag, the prefix :func:`remove_app_agent_launches`
#: matches; it must not collide across the apps installed on one host.
_TAG_HEX = 8

#: Hex digits of the agent tag. A plain hash: the name need not be secret, because
#: kiro-cli is started where no checkout spec can sit (:func:`launch_process_cwd`).
_AGENT_TAG_HEX = 24

#: The data-home directory that holds :data:`_LAUNCH_CWD_NAME`. Read-only in the Linux
#: sandbox (``sandbox._CREW_READONLY_LEAVES``), precreated before every spawn so the seal
#: has a target, and write-protected from the file tools. Spelled here and in
#: ``sandbox_leaves``; ``test_app_agent_launch_copy`` pins the two equal.
_LAUNCH_DIR_LEAF = "app-agent-launch"
#: The empty directory a launch copy's kiro-cli process starts in.
_LAUNCH_CWD_NAME = "cwd"

#: Serializes a publication against a removal in this process.
_LAUNCH_FILE_LOCK = threading.Lock()

#: Guards :data:`_SEARCH_COPIES` and :data:`_LAUNCH_SOURCES` alone, and is never held
#: across file I/O, so the event loop may read them without waiting on a publication.
_LAUNCH_META_LOCK = threading.Lock()

#: Launch copies whose published view is a skill-search agent, by name: the
#: projection's own verdict (``project_agent_view``), kept so the spawn holds the
#: copy exactly as the projection would have. Read under :data:`_LAUNCH_META_LOCK`.
_SEARCH_COPIES: set[str] = set()

#: Launch copy name -> the registered spec's file stem (``<app>--<agent>``), recorded
#: on publication. The gateway's MCP overlay keeps that stem, so a copy's pooled stubs
#: are found under it rather than by the bare agent name, which several apps' agents
#: and a user's own spec can share. Read under :data:`_LAUNCH_META_LOCK`.
_LAUNCH_SOURCES: dict[str, str] = {}


class AppAgentLaunchError(RuntimeError):
    """The launch copy could not be produced; the app-owned turn must not run.

    ``code`` is stable and logged; ``detail`` is the sentence the chat shows.

    * ``not_installed`` -- the app's registered spec is absent or does not declare
      the agent.
    * ``unverifiable`` -- the registered entry, the file at the copy's path, or the
      launch directory could not be used safely (a link, a protected target, an
      unreadable file, a launch directory that is not empty).
    * ``foreign`` -- a file at the copy's path is not this module's.
    * ``shadowed`` -- another user-level spec declares the copy's name.
    * ``no_skill_view`` -- the registered spec cannot get a native skill view (its
      ``kirocrew-core`` or ``skill_search`` is restricted), as any Kiro spawn refuses.
    * ``write_failed`` -- the copy could not be written.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{detail} [{code}]")
        self.code = code
        self.detail = detail


def _tag(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:_TAG_HEX]


def app_launch_prefix(app_name: str) -> str:
    return f"{APP_AGENT_LAUNCH_PREFIX}{_tag(app_name)}-"


def launch_process_cwd() -> Path:
    """The empty directory kiro-cli is started in when it runs a launch copy.

    kiro-cli finds project agents in its PROCESS working directory, not the ACP
    session's; its tools, ``file://`` resources and ``AGENTS.md`` resolve against the
    session's, while the MCP servers it starts itself begin here. So a process started
    here reads no checkout's ``.kiro/agents`` while its session still works in the
    checkout. Created owner-only on first use; refuses
    a link or a file at either name, and a directory that is not empty, so nothing
    placed here before the spawn can be read as a spec.
    """
    from kiro_crew import platform_compat
    from kiro_crew.config.paths import data_home

    leaf = data_home() / _LAUNCH_DIR_LEAF
    path = leaf / _LAUNCH_CWD_NAME
    try:
        for directory in (leaf, path):
            # Judged before the owner-only narrowing, which follows a link.
            if os.path.lexists(directory) and not stat.S_ISDIR(os.lstat(directory).st_mode):
                raise OSError("not a directory")
            platform_compat.make_owner_only_dir(directory)
            if not stat.S_ISDIR(os.lstat(directory).st_mode):
                raise OSError("not a directory")
        entries = os.listdir(path)
    except OSError as exc:
        raise AppAgentLaunchError("unverifiable", f"could not use {path}: {exc}") from exc
    if entries:
        raise AppAgentLaunchError(
            "unverifiable", f"{path} must be empty; remove what is in it and retry."
        )
    return path


def launch_cwd_roots(process_cwd: str) -> tuple[str, ...]:
    """Both spellings of *process_cwd*, as given and resolved, for :func:`map_process_cwd_paths`.

    kiro-cli may report the directory as its own ``getcwd()`` does, which resolves a
    symlinked data home. Blocking (``realpath``): call it once, off the event loop.
    """
    given = os.path.normpath(process_cwd)
    return tuple(dict.fromkeys((given, os.path.normpath(os.path.realpath(process_cwd)))))


def map_process_cwd_paths(update: object, roots: tuple[str, ...], session_cwd: str) -> None:
    """Point the paths of one tool call at what the tool touched, in place.

    *roots* are the launch directory's spellings (:func:`launch_cwd_roots`). String
    work only (``$VAR`` and ``~`` expansion read the environment), so the reader loop can call it
    on every frame.

    kiro-cli runs the tool in the session's directory but reports the ``diff`` path
    resolved and normalised against its PROCESS directory: ``../sib/x`` comes back as
    ``<launch parent>/sib/x``, naming neither the file written nor anything the edit
    gates should judge. ``locations`` carries the spelling the tool was given, so:

    * every ``locations`` path is resolved as the tool resolved it: ``$VAR`` and ``~``
      expanded; a Windows ``%VAR%``, which the tool keeps literal and this host
      expands, is made unanchored when the two readings name different files,
      a relative one joined to *session_cwd*;
    * a ``diff`` path takes the ONE spelling ``locations`` names, resolved the same
      way, whatever kiro-cli reported;
    * with no ``locations``, a ``diff`` path inside one of *roots* moves to the same
      place under *session_cwd*;
    * any other ``diff`` path -- several spellings, several diff blocks (the gates
      judge only the first), or no spelling and outside *roots* -- is
      made relative: the edit gates treat a relative diff path as unanchored and
      refuse the call rather than judge a file the tool may not have touched.
    """
    if not (roots and session_cwd) or not isinstance(update, dict):
        return

    def resolved(spelling: str) -> str:
        paths = {
            os.path.normpath(p if os.path.isabs(p) else os.path.join(session_cwd, p))
            for p in _expanded_spellings(spelling)
        }
        # The tool and this host read a Windows ``%VAR%`` apart: judge neither file.
        return paths.pop() if len(paths) == 1 else unanchored(spelling)

    def unanchored(value: str) -> str:
        return os.path.join("unanchored", os.path.basename(value) or "path")

    def under_root(path: str) -> str | None:
        for root in roots:
            if path == root:
                return session_cwd
            if path.startswith(root + os.sep):
                return os.path.join(session_cwd, os.path.relpath(path, root))
        return None

    locations = update.get("locations")
    spellings: list[str] = []
    if isinstance(locations, list):
        for item in locations:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
                spellings.append(item["path"])
                item["path"] = resolved(item["path"])
    targets = {resolved(spelling) for spelling in spellings}
    content = update.get("content")
    if not isinstance(content, list):
        return
    diffs = [
        item
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "diff"
        and isinstance(item.get("path"), str)
        and item["path"]
    ]
    for item in diffs:
        value = item["path"]
        if len(diffs) == 1 and len(targets) == 1:
            item["path"] = next(iter(targets))
            continue
        mapped = None if targets or len(diffs) > 1 else under_root(os.path.normpath(value))
        if mapped is not None:
            item["path"] = mapped
        else:
            item["path"] = unanchored(value)


def app_agent_launch_name(app_name: str, agent: str, *, unattended: bool = False) -> str:
    """The reserved name *app_name*'s agent *agent* launches under on kiro-cli.

    An unattended task's copy has a name of its own (:func:`publish_app_agent_launch`).
    """
    source = f"{app_name}/{agent}/unattended" if unattended else f"{app_name}/{agent}"
    agent_tag = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return f"{app_launch_prefix(app_name)}{agent_tag[:_AGENT_TAG_HEX]}"


def is_owned_launch_spec(data: object) -> bool:
    """Whether a parsed spec carries this module's owner marker."""
    if not isinstance(data, dict):
        return False
    description = data.get("description")
    return isinstance(description, str) and description.startswith(OWNER_MARKER)


def registered_spec_path(app_name: str, agent: str, agents_dir: Path | None = None) -> Path:
    """Where *app_name*'s agent *agent* is registered: ``<agents dir>/<app>--<agent>.json``.

    The one file the launch copy and the copy's skill scope are read from, by path,
    never by a name lookup that could reach a checkout's same-named spec.
    """
    from kiro_crew.apps import bridges

    directory = agents_dir if agents_dir is not None else bridges._kiro_agents_dir()
    return directory / (bridges._safe_link_name(bridges._namespace(app_name, agent)) + ".json")


def _read_registered_spec(app_name: str, agent: str, agents_dir: Path) -> dict[str, Any]:
    """The app's registered ``<app>--<agent>.json``, proven to declare *agent*."""
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.apps.manager import _screened_spec_path

    path = registered_spec_path(app_name, agent, agents_dir)
    # Screened before the reader resolves it, so a link to a protected location or
    # an untrusted share is refused without being followed.
    screened = _screened_spec_path(path)
    if screened is None:
        raise AppAgentLaunchError(
            "unverifiable",
            f"the agent entry at {path} could not be verified as the app's own agent. "
            "Fix or remove that entry, then run the command again from the command palette.",
        )
    data = _read_agent_spec(screened, operation="app_agent_launch", source="unknown")
    if not (isinstance(data, dict) and data.get("name", path.stem) == agent):
        raise AppAgentLaunchError(
            "not_installed", f"the app's agent {agent!r} is not registered at {path}."
        )
    return data


def _read_current(target: Path) -> dict[str, Any] | None:
    """The copy now at *target*, ``None`` when absent; raises when it cannot be judged."""
    from kiro_crew.agent_discovery import _read_agent_spec

    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AppAgentLaunchError("unverifiable", f"could not inspect {target}: {exc}") from exc
    # This module only ever writes regular files; a link or anything else is not ours.
    if not stat.S_ISREG(info.st_mode):
        raise AppAgentLaunchError(
            "foreign", f"{target} is not a regular file; refusing to write through it."
        )
    data = _read_agent_spec(target, operation="app_agent_launch", source="unknown")
    if not isinstance(data, dict) or not is_owned_launch_spec(data):
        raise AppAgentLaunchError(
            "foreign",
            f"{target} exists and was not written by Kiro Crew; it is not overwritten. "
            "Remove it, then run the command again from the command palette.",
        )
    return data


def is_search_launch_copy(name: str) -> bool:
    """Whether the launch copy *name* was published as a skill-search agent's view."""
    with _LAUNCH_META_LOCK:
        return name in _SEARCH_COPIES


def _skill_view(
    app_name: str, agent: str, spec: dict[str, Any], source: Path
) -> tuple[dict[str, Any], bool]:
    """*spec* as the native skill view every Kiro launch runs (``acp.skill_projection``).

    ``skill://`` resources are dropped and the agent's skills are served through
    ``kirocrew-core``'s ``skill_search``, scoped to this registered file; every other
    field is the app's own. Under the registry ceiling (registry mode on a sign-in an
    admin registry may govern, with no ``mcp_registry_local_control_plane`` opt-in)
    the copy is left as authored and is no search copy,
    as every projected view is. One copy serves every workspace, so the view is built as
    if the workspace lends inherited skill trees: the search tool is then present
    for an unmapped agent too, and a workspace that lends none leaves it with nothing
    to find. A spec the projection refuses a view for refuses the turn, with the
    projection's own sentence.
    """
    from kiro_crew.agent_sdk.drivers.acp import native_skill_view
    from kiro_crew.config.paths import data_home

    view, search, refusal = native_skill_view(
        spec, source, agent, crew_home_id=data_home().absolute().as_posix()
    )
    if view is None:
        raise AppAgentLaunchError(
            "no_skill_view",
            f"the app's agent {app_name}/{agent} cannot get a skill view: {refusal}",
        )
    return view, search


def unattended_view(spec: dict[str, Any]) -> dict[str, Any]:
    """*spec* without the MCP servers Kiro Crew wrote into it, and the ``tools`` refs to them.

    An entry carrying Kiro Crew's authorship marker (``mcp_provenance.is_marked``) was
    written into the app's registered file by Kiro Crew, or an edition extending it, and
    not declared by the app. An unattended task runs only what the app declared, so its
    agent neither runs nor is judged by such an entry. Every other field is *spec*'s own.
    """
    from kiro_crew.apps.agent_turn_limits import _server_ref
    from kiro_crew.mcp_provenance import is_marked

    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return spec
    marked = {name for name, entry in servers.items() if is_marked(entry)}
    if not marked:
        return spec
    out = {**spec, "mcpServers": {n: e for n, e in servers.items() if n not in marked}}
    tools = spec.get("tools")
    if isinstance(tools, list):
        out["tools"] = [
            tool
            for tool in tools
            if not isinstance(tool, str) or (_server_ref(tool) or ("",))[0] not in marked
        ]
    return out


def _declared_tools_only(view: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """*view* without the MCP tools and servers the app did not declare in *source*.

    An unattended task's agent runs only what the app declared: a tool the gateway adds
    (``@kirocrew-core/skill_search`` and its server) is one more call nobody chose, so
    its copy leaves it out, and the agent gets no skill search. A server Kiro Crew wrote
    into *source* itself is not the app's declaration either (:func:`unattended_view`).
    """
    source = unattended_view(source)
    declared = source.get("tools")
    declared_tools = set(declared) if isinstance(declared, list) else set()
    servers = source.get("mcpServers")
    declared_servers = set(servers) if isinstance(servers, dict) else set()
    out = dict(view)
    tools = view.get("tools")
    if isinstance(tools, list):
        out["tools"] = [
            tool
            for tool in tools
            if not (isinstance(tool, str) and tool.startswith("@") and tool not in declared_tools)
        ]
    view_servers = view.get("mcpServers")
    if isinstance(view_servers, dict):
        out["mcpServers"] = {
            name: entry for name, entry in view_servers.items() if name in declared_servers
        }
    return out


def publish_app_agent_launch(app_name: str, agent: str, *, unattended: bool = False) -> str:
    """Copy *app_name*'s registered spec for *agent* to its launch name; return the name.

    Raises :class:`AppAgentLaunchError` on every failure and never returns a name
    whose file is not on disk. Writes only when the content changed. Blocking file
    I/O: call it off the event loop. An *unattended* task's copy, under a name of its
    own, carries only the MCP tools and servers the app declared
    (:func:`_declared_tools_only`).
    """
    from kiro_crew.agent import _atomic_json_write
    from kiro_crew.agent_sdk import agents_dir_competing_claim
    from kiro_crew.apps import bridges

    name = app_agent_launch_name(app_name, agent, unattended=unattended)
    agents_dir = bridges._kiro_agents_dir()
    target = agents_dir / f"{name}.json"
    with _LAUNCH_FILE_LOCK:
        source = _read_registered_spec(app_name, agent, agents_dir)
        launch, search = _skill_view(
            app_name, agent, source, registered_spec_path(app_name, agent, agents_dir)
        )
        if unattended:
            launch, search = _declared_tools_only(launch, source), False
        launch["name"] = name
        launch["description"] = (
            f"{OWNER_MARKER} of {app_name}/{agent}; written before each turn, do not edit."
        )
        current = _read_current(target)
        claim = agents_dir_competing_claim(name, agents_dir, target)
        if claim is not None:
            if claim.kind == "claimed":
                raise AppAgentLaunchError(
                    "shadowed",
                    f"{Path(claim.detail).name} in {agents_dir} also declares the name "
                    f"{name!r}, which Kiro Crew reserves for this app's agent. Remove it, "
                    "then run the command again from the command palette.",
                )
            raise AppAgentLaunchError("unverifiable", claim.detail)
        if current != launch:
            from kiro_crew.host_import_ledger import crew_written

            try:
                payload = (json.dumps(launch, indent=2) + "\n").encode("utf-8")
                with crew_written(target, launch.get("hooks"), payload=payload, copied=True):
                    _atomic_json_write(target, launch)
            except Exception as exc:  # noqa: BLE001 -- every write failure refuses the turn
                raise AppAgentLaunchError(
                    "write_failed", f"could not write {target}: {exc}"
                ) from exc
            logger.info("App agent launch copy written: %s", target)
        stem = registered_spec_path(app_name, agent, agents_dir).stem
        with _LAUNCH_META_LOCK:
            if search:
                _SEARCH_COPIES.add(name)
            else:
                _SEARCH_COPIES.discard(name)
            _LAUNCH_SOURCES[name] = stem
    return name


def launch_source_stem(name: str) -> str | None:
    """The registered spec's file stem the launch copy *name* was published from.

    ``None`` for a name this process has not published.
    """
    with _LAUNCH_META_LOCK:
        return _LAUNCH_SOURCES.get(name)


def read_launch_copy(name: str, agents_dir: Path | None = None) -> dict[str, Any]:
    """The launch copy *name*, read by its user-level path, never by a name lookup.

    Raises :class:`AppAgentLaunchError` (``unverifiable``) when it is not this module's
    regular file: a session must not judge a spec other than the one kiro-cli runs.
    """
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.apps import bridges

    directory = agents_dir if agents_dir is not None else bridges._kiro_agents_dir()
    path = directory / f"{name}.json"
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError("not a regular file")
    except OSError as exc:
        raise AppAgentLaunchError("unverifiable", f"could not read {path}: {exc}") from exc
    data = _read_agent_spec(path, operation="app_agent_launch", source="unknown")
    if not isinstance(data, dict) or not is_owned_launch_spec(data):
        raise AppAgentLaunchError("unverifiable", f"{path} is not a launch copy.")
    return data


def is_app_agent_launch_copy(path: Path, *, prefix: str, kept: Collection[str]) -> bool:
    """Whether *path* is this app's removable launch copy under *prefix*."""
    if path.suffix != ".json" or path.name in kept or not path.name.startswith(prefix):
        return False
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        from kiro_crew.agent_discovery import _read_agent_spec

        data = _read_agent_spec(path, operation="app_agent_launch", source="unknown")
        return is_owned_launch_spec(data)
    except OSError:
        return False


def app_agent_launch_copy_predicate(
    app_name: str, *, keep_agents: Collection[str] = ()
) -> Callable[[Path], bool]:
    """Build the launch-copy ownership check for one app removal sweep."""
    prefix = app_launch_prefix(app_name)
    kept = {
        f"{app_agent_launch_name(app_name, agent, unattended=unattended)}.json"
        for agent in keep_agents
        for unattended in (False, True)
    }
    return lambda path: is_app_agent_launch_copy(path, prefix=prefix, kept=kept)


def remove_app_agent_launches(app_name: str, *, keep_agents: Collection[str] = ()) -> int:
    """Remove the launch copies *app_name*'s agents left in the agents directory.

    The copies of the agents named in *keep_agents* stay. Only regular files
    carrying :data:`OWNER_MARKER` are removed. Best-effort: an unreadable
    directory or file is skipped.
    """
    from kiro_crew.apps import bridges

    agents_dir = bridges._kiro_agents_dir()
    is_launch_copy = app_agent_launch_copy_predicate(app_name, keep_agents=keep_agents)
    removed = 0
    with _LAUNCH_FILE_LOCK:
        try:
            names = bridges._agents_dir_names()
        except OSError:
            return 0
        for path in (agents_dir / name for name in names):
            try:
                if not is_launch_copy(path):
                    continue
                path.unlink()
                removed += 1
            except OSError:
                continue
    if removed:
        logger.info("Removed %d app agent launch copy(ies) for app %s", removed, app_name)
    return removed


# ── A turn that opens its session by the agent's name ────────────────────────


def app_agent_runs_as_copy(backend: str | None) -> bool:
    """Whether an app's own agent on *backend* runs as its launch copy: on kiro-cli only.

    kiro-cli resolves an agent's name in its process directory first, so a turn there
    asks for the copy (:func:`publish_app_agent_launch`), Kiro's skill view of the
    registered spec. KAS reads the registered file through the session's binding
    (:func:`read_bound_app_spec`) and takes the spec as written, ``skill://`` resources
    included, so it gets no copy and needs no Kiro skill view.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

    return backend == ACP_BACKEND_KIRO


async def app_agent_turn_backend(
    sessions: Any,
    session_key: str,
    cfg: Any = None,
    backend_override: str | None = None,
    *,
    new_chat: bool = False,
) -> str | None:
    """The backend the turn about to claim *session_key* would run on.

    A live provider registered under the key is the one the claim reuses, so its own
    identity answers (None when it names none). Otherwise the claim allocates through
    the same member-aware selector this reads, from *cfg* (loaded when None), with the
    *backend_override* the claim is sent with in place of the session's pick. With
    *new_chat* the key holds nothing, so a pick left by an earlier chat is not read. The
    claimed provider is checked again after the claim (:func:`claimed_launch_refusal`);
    this read only spares a refused turn its cold start and decides whether the turn
    launches the app's copy (:func:`app_agent_runs_as_copy`).
    """
    provider = sessions.get_provider(session_key)
    if provider is not None and await sessions.is_provider_alive(session_key) is True:
        return launch_provider_backend(provider)
    if cfg is None:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend, session_backend_pick

    pick = backend_override
    if pick is None and not new_chat:
        pick = session_backend_pick(session_key)
    return select_provider_backend(
        session_key,
        cfg.agent.member_acp_backend,
        cfg.agent.acp_backend,
        backend_override=pick,
        crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
        required_pick=None,
    )


def app_agent_launch_plan(
    app_name: str, agent: str, backend: str | None, *, unattended: bool = False
) -> tuple[str | None, str]:
    """``(refusal, launch copy)`` for a turn on *app_name*'s own *agent*, before its claim.

    For any caller that opens a session on the agent by its name: the palette path
    (``dashboard.chat_turn.turn_admission``) and an app's agent turn. *agent* must be
    the app's registered spec and the only user-level spec declaring it
    (``apps.manager.app_command_agent_refusal``). On a *backend* that runs the agent as
    its launch copy (:func:`app_agent_runs_as_copy`, read by
    :func:`app_agent_turn_backend`), the copy is published
    (:func:`publish_app_agent_launch`) and kiro-cli starts in :func:`launch_process_cwd`;
    on any other the copy is ``""``, and the claimed session is judged by
    :func:`claimed_launch_refusal` either way. The refusal is ``None`` when the turn may
    run. An *unattended* task's copy is its own (:func:`publish_app_agent_launch`).
    Blocking file I/O: call it off the event loop.
    """
    from kiro_crew.apps.manager import app_agent_launch_refusal, app_command_agent_refusal

    refused = app_command_agent_refusal(app_name, agent)
    if refused:
        return refused, ""
    if app_agent_runs_as_copy(backend):
        try:
            return None, publish_app_agent_launch(app_name, agent, unattended=unattended)
        except AppAgentLaunchError as exc:
            return app_agent_launch_refusal(app_name, exc.detail), ""
    return None, ""


def launched_copy_names(provider: object) -> set[str]:
    """Every launch-copy name the layers of *provider* say kiro-cli was asked for.

    The allocation stamps it on the provider (``app_launch_agent``) and the Kiro
    runtime keeps it (``_launch_agent``); the agent's own name stays on ``_agent``.
    """
    from kiro_crew.wrapper_chain import wrapper_chain

    names: set[str] = set()
    for node in wrapper_chain(provider):
        for attr in ("app_launch_agent", "_launch_agent"):
            name = getattr(node, attr, None)
            if isinstance(name, str) and name:
                names.add(name)
    return names


def launch_provider_backend(provider: Any) -> str | None:
    """The backend id *provider*'s own capabilities name, or None when it names none.

    A provider that carries no real :class:`SessionCapabilities` -- a wrapper, a test
    double, a future adapter -- names no backend, and every caller treats that as
    refused rather than as the default id.
    """
    from kiro_crew.agent_sdk.capabilities import SessionCapabilities

    caps = getattr(provider, "capabilities", None)
    if not isinstance(caps, SessionCapabilities):
        return None
    return caps.backend


def provider_bills_credits(provider: Any) -> bool:
    """Whether the harness serving *provider* reports what a prompt cost in credits.

    One that names no backend does not (:func:`launch_provider_backend`).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_BILL_CREDITS

    backend = launch_provider_backend(provider)
    return backend is not None and backend in ACP_BACKENDS_BILL_CREDITS


def app_agent_backend_allowed(backend: str | None) -> bool:
    """Whether an app's own agent may run on *backend*: it launches from the agent spec.

    An app's own agent runs only where the spec is what the harness mounts
    (``Routing.AGENT_SPEC``); any other backend would run the app-authored prompt
    without the app's spec. No backend (``None``) is refused.
    """
    from kiro_crew.agent_sdk.backends import Routing, routing_for

    return backend is not None and routing_for(backend) is Routing.AGENT_SPEC


def app_agent_host_allowed(provider: Any) -> bool:
    """:func:`app_agent_backend_allowed` for the backend *provider* names."""
    return app_agent_backend_allowed(launch_provider_backend(provider))


def runs_app_agent_launch(provider: Any, launch_name: str) -> bool:
    """Whether kiro-cli behind *provider* was asked for *launch_name* and nothing else.

    Fail closed: a provider that names no launch copy cannot show it runs the copy, so
    it does not.
    """
    return bool(launch_name) and launched_copy_names(provider) == {launch_name}


def claimed_launch_refusal(app_name: str, provider: object, launch: str) -> str | None:
    """Why the session *provider* claimed for *app_name*'s agent must not run, or ``None``.

    Its backend must launch the agent from the spec (:func:`app_agent_host_allowed`).
    Where the agent runs as its copy (:func:`app_agent_runs_as_copy`, kiro-cli) the
    process must also have been asked for the launch copy *launch* and nothing else
    (:func:`runs_app_agent_launch`): a session
    started under the bare name was resolved where a work dir's ``.kiro/agents`` could
    stand in for the app's spec. Reads the app's manifest for a refusal's label; call
    it off the event loop.
    """
    from kiro_crew.apps.manager import app_agent_backend_refusal, app_agent_launch_refusal

    if not app_agent_host_allowed(provider):
        return app_agent_backend_refusal(app_name)
    if app_agent_runs_as_copy(launch_provider_backend(provider)) and not runs_app_agent_launch(
        provider, launch
    ):
        return app_agent_launch_refusal(
            app_name, "the session did not start from the app's own agent spec; try again."
        )
    return None


# ── KAS: the projection bound to the registered file ────────────────────────

#: Session key -> (app, agent, unattended): the app's own agent the session runs as, and
#: whether an unattended task runs it. The gateway sets it before an admitted app-owned
#: turn claims its session, and removes it before any other turn of the key claims one
#: (a slot switched to another agent, or a new slot created under a deleted one's
#: name), so only an app-owned turn's session is ever bound. Read by the KAS projection
#: (``acp.harness.kas``) and, for an unattended task, by :func:`unattended_session_stubs`.
#: Process-local, like the sessions it binds. Read under :data:`_KAS_BINDING_LOCK`.
_KAS_BINDINGS: dict[str, tuple[str, str, bool]] = {}
_KAS_BINDING_LOCK = threading.Lock()


def bind_session_app_agent(
    session_key: str, app_name: str, agent: str, *, unattended: bool = False
) -> None:
    """Bind *session_key*'s agent *agent* to *app_name*'s registered spec.

    KAS takes no agent name: Crew reads the spec it sends. A name the user level
    declares resolves there whatever the checkout holds, but a name the user level
    stops declaring -- the app switched off between the turn's check and the session
    start -- would fall back to the checkout. A bound session's projection reads the
    registered file by its path instead, and refuses when it is gone
    (:func:`read_bound_app_spec`). An *unattended* task's session reads the view that
    task is judged by (:func:`unattended_view`).
    """
    if not (session_key and app_name and agent):
        return
    with _KAS_BINDING_LOCK:
        _KAS_BINDINGS[session_key] = (app_name, agent, unattended)


def unbind_session_app_agent(session_key: str) -> None:
    """Remove *session_key*'s binding, for a turn of the key not bound to an app's agent."""
    if not session_key:
        return
    with _KAS_BINDING_LOCK:
        _KAS_BINDINGS.pop(session_key, None)


def session_is_app_bound(session_key: str) -> bool:
    """Whether *session_key* is bound to an app's agent (:func:`bind_session_app_agent`)."""
    with _KAS_BINDING_LOCK:
        return bool(session_key) and session_key in _KAS_BINDINGS


#: Session key -> the app whose own agent a scheduled run on that key runs
#: (:func:`bind_scheduled_run`). Read only for the app's masks (:func:`bound_app`), so the
#: KAS projection of a scheduled run is unchanged. Under :data:`_KAS_BINDING_LOCK`.
_SCHEDULED_APPS: dict[str, str] = {}


class ScheduledRunRefused(RuntimeError):
    """A scheduled run's agent name is claimed by two or more spec files and no pin picks one.

    Which app's rules (``agentHomeMasks``, ``agentWritableDirs``) apply is then unknown, so
    the run is refused instead of started with none.
    """


def bind_scheduled_run(session_key: str, agent: str) -> bool:
    """Bind a scheduled run's *session_key* to the app whose registered spec of *agent* runs.

    A cron or ``agent_sequence`` step runs an app's agent by its bare name on a key no
    palette launch bound, so without this its spawn would start without the app's
    ``agentHomeMasks`` and ``agentWritableDirs``. The app is the owner of the file a
    session of *agent* runs (``agent.session_agent_spec_path``, pins followed), by the
    installed app whose registration writes that file (:func:`_registration_owner`),
    never a name match among installed apps. The binding holds whether or not that app's
    manifest can be read, so the spawn refuses an unreadable one. Called before the
    run's session is allocated, so the spawn, the pool and the runtime-sharing checks
    all see the app; :func:`release_scheduled_run` ends it when the run's session is
    reset or its claim fails. Blocking (reads the agents folder); call it off the event
    loop. True when a binding was made. Raises :class:`ScheduledRunRefused`, after
    logging it, when two or more files claim *agent*, one of them an app's, and no pin
    picks one.
    """
    if not (session_key and agent):
        return False
    try:
        owner = _registered_owner(agent)
    except ScheduledRunRefused as exc:
        with _KAS_BINDING_LOCK:
            _SCHEDULED_APPS.pop(session_key, None)
        logger.error("%s", exc)
        raise
    with _KAS_BINDING_LOCK:
        if not owner:
            _SCHEDULED_APPS.pop(session_key, None)
            return False
        _SCHEDULED_APPS[session_key] = owner
    return True


def _registered_owner(agent: str) -> str:
    """The app whose registered spec a session of *agent* runs, or ``""``.

    ``""`` too when the name resolves to no file. Two or more claimants with no pin
    that picks one raise :class:`ScheduledRunRefused` naming each file when at least one
    of them is an app's (:func:`_registration_owner`); otherwise the session starts
    unbound and its runtime applies its own rule for the duplicate.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.agent_discovery import AmbiguousAgentSpecError
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        path = session_agent_spec_path(agent)
        if path is None or path.parent.resolve() != kiro_agents_dir().resolve():
            return ""
    except AmbiguousAgentSpecError as exc:
        if not any(_registration_owner(Path(p)) for p in exc.paths):
            return ""
        files = ", ".join(sorted(Path(p).name for p in exc.paths)) or str(exc)
        raise ScheduledRunRefused(
            f"scheduled run of agent {agent!r} not started: {files} all declare that name "
            f"and no agent.spec_pins entry picks one, so which app's rules apply is unknown; "
            f"pin one with `kirocrew agent pin {agent} <file>`"
        ) from exc
    except Exception:  # noqa: BLE001 - the session start's own resolution refuses it
        logger.debug("scheduled run: spec of agent %r unresolved", agent, exc_info=True)
        return ""
    return _registration_owner(path)


def _registration_owner(path: Path) -> str:
    """The installed app whose registration writes the spec at *path*, or ``""``.

    That is an app whose manifest declares an agent ``<name>`` registered as *path*
    (:func:`registered_spec_path`), read from where registration reads it, whatever
    name selected the file. An installed app of that prefix whose manifest cannot be
    read keeps the claim, so the spawn refuses instead of starting without its rules.
    Blocking file I/O.
    """
    from kiro_crew.apps.bridges import _safe_link_name
    from kiro_crew.apps.manager_lookup import _declared_agents, installed_app_names
    from kiro_crew.apps.manager_records import apps_dir
    from kiro_crew.config.paths import kiro_agents_dir

    if path.suffix != ".json" or path.parent.resolve() != kiro_agents_dir().resolve():
        return ""
    for app in installed_app_names():
        prefix = _safe_link_name(app + "/")
        if not path.stem.startswith(prefix):
            continue
        declared = _declared_agents(apps_dir() / app)
        if declared is None or path.stem[len(prefix) :] in declared[2]:
            return app
    return ""


def release_scheduled_run(session_key: str) -> None:
    """End :func:`bind_scheduled_run`'s binding of *session_key*."""
    with _KAS_BINDING_LOCK:
        _SCHEDULED_APPS.pop(session_key, None)


def bound_app(session_key: str) -> str:
    """The app whose own agent *session_key* runs, or ``""`` when it runs none.

    Bound by an app-owned turn (:func:`bind_session_app_agent`) or by a scheduled run
    (:func:`bind_scheduled_run`).
    """
    if not session_key:
        return ""
    with _KAS_BINDING_LOCK:
        bound = _KAS_BINDINGS.get(session_key)
        return bound[0] if bound else _SCHEDULED_APPS.get(session_key, "")


def read_bound_app_spec(
    session_key: str, agent: str, *, at_spawn: bool = False
) -> dict[str, Any] | None:
    """The registered spec *session_key*'s *agent* is bound to, or ``None`` when unbound.

    Read by its path through the screened, hardened reader and proven to declare
    *agent*, never looked up by name. Raises :class:`AppAgentLaunchError` when the
    bound file is missing, unverifiable or declares another agent: the session must
    not start rather than run a checkout's same-named spec. Does filesystem I/O.
    An unattended task's binding reads the spec's :func:`unattended_view`, the one its
    task is judged by. *at_spawn* asks for the spec the session starts from: an attended
    binding's with its template's spawn-time additions merged
    (``template_mcp_additions.merge_at_spawn``), an unattended one's with none, since
    its judgment never reads them.
    """
    if not (session_key and agent):
        return None
    with _KAS_BINDING_LOCK:
        bound = _KAS_BINDINGS.get(session_key)
    if bound is None or bound[1] != agent:
        return None
    from kiro_crew.apps import bridges

    app_name, _, unattended = bound
    spec = _read_registered_spec(app_name, agent, bridges._kiro_agents_dir())
    if unattended:
        return unattended_view(spec)
    if at_spawn:
        from kiro_crew.template_mcp_additions import merge_at_spawn

        return merge_at_spawn(agent, spec)
    return spec


def unattended_session_stubs(
    session_key: str, stubs: list[dict[str, Any]], launch_spec: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """*stubs* without the broker stubs of servers *session_key*'s unattended task does not run.

    A stub in ``session/new`` or ``session/load`` mounts its server whatever the spec holds, so a
    session an unattended task's binding holds keeps only the stubs of servers
    :func:`unattended_view` holds in the ``mcpServers`` of the spec the session runs: *launch_spec*,
    the launch copy kiro-cli runs, when one is given, else the bound registered spec. A stub of a
    server the view holds is kept as it is, refusing or not, as in every other session. Every other
    session's *stubs* are returned as they are. Reading the registered spec raises
    :class:`AppAgentLaunchError` as :func:`read_bound_app_spec` does, so the session does not start.
    """
    with _KAS_BINDING_LOCK:
        bound = _KAS_BINDINGS.get(session_key)
    if not (stubs and bound and bound[2]):
        return stubs
    spec = launch_spec
    if spec is None:
        from kiro_crew.apps import bridges

        spec = _read_registered_spec(bound[0], bound[1], bridges._kiro_agents_dir())
    servers = unattended_view(spec).get("mcpServers")
    if not isinstance(servers, dict):
        return []
    return [stub for stub in stubs if stub.get("name") in servers]
