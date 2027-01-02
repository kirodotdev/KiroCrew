"""The crewmate's own-record tools (``kirocrew-mate``) on a crewmate's spec.

Two questions about that one server, answered in one place:

* :func:`spec_has_mate_tools` / :func:`binding_has_mate_tools` -- whether a
  crewmate's sessions load the server, so the text Crew writes for it (its
  identity, its first welcome, the goal nudges) names the tools only when they
  are there, and points the user at the Goals tab when they are not.
* :func:`grant_mate_tools_to_new_member` -- the creation-time outcome for the
  server. A crewmate on its own file gets ``kirocrew-mate`` from the gateway
  (its conductor and its worker base both declare it), so the grant writes
  nothing to that file and answers ``platform_provided``. A platform server is
  never written into a crewmate's file by creation; an entry that names one
  with no transport is dropped wherever the file is written or read
  (:func:`kiro_crew.mate_worker.drop_partial_platform_servers`).

Blocking IO throughout; callers run it off the event loop.

The same spec read answers one question about the crewmate's other tools:
:func:`spec_has_file_write` / :func:`binding_has_file_write`, whether its sessions
mount a built-in that writes files, so the briefing instruction does not tell a
crewmate on a no-write template (the conductors) to keep a file it cannot write.
"""

from __future__ import annotations

import fnmatch
import logging
import re
from pathlib import Path
from typing import Any, Callable

from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.platform.tool_names import (
    KIRO_TOOL_ALIASES,
    expand_kiro_cli_tool_exclusions,
    expand_kiro_cli_tool_names,
)

logger = logging.getLogger(__name__)

MATE_SERVER = "kirocrew-mate"
_MATE_REF = f"@{MATE_SERVER}"
# A spec file stem: no separator, no leading dot, so it cannot leave its directory.
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")

# Outcomes of :func:`grant_mate_tools_to_new_member`; none of them writes anything.
GRANTED = "granted"
TEMPLATE_HAS_IT = "template_has_it"
TEMPLATE_MUTES_IT = "template_mutes_it"
DEFAULT_TEMPLATE = "default_template"
NOT_A_MEMBER = "not_a_member"
ALREADY_ENROLLED = "already_enrolled"
POLICY_WITHHOLDS = "policy_withholds"
SERVER_UNAVAILABLE = "server_unavailable"
BACKEND_UNSUPPORTED = "backend_unsupported"
MATE_FILE_MISSING = "mate_file_missing"
PLATFORM_PROVIDED = "platform_provided"
FAILED = "failed"


def _referenced(tools: Any) -> bool:
    """Whether a ``tools`` list mounts the server: its ref, one of its tools, or ``*``."""
    if not isinstance(tools, list):
        return False
    return any(
        isinstance(t, str) and (t in ("*", _MATE_REF) or t.startswith(_MATE_REF + "/"))
        for t in tools
    )


def _server_entry(spec: Any) -> Any:
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    return servers.get(MATE_SERVER) if isinstance(servers, dict) else None


def spec_has_mate_tools(spec: Any) -> bool:
    """Whether *spec* launches ``kirocrew-mate`` and mounts its tools."""
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    entry = _server_entry(spec)
    if not isinstance(entry, dict) or mcp_entry_is_muted(entry):
        return False
    return _referenced(spec.get("tools"))


def _read_template(
    name: str,
    workspace: str,
    project_dir: str | Path | None = None,
    *,
    declared: bool = False,
) -> dict | None:
    """The spec a session in *workspace* runs for *name*, project scope first.

    The exact ``<name>.json`` / ``<name>.md`` candidates are read, and by default
    nothing else. A candidate that exists but cannot be read answers ``None``
    rather than falling through to another scope.

    *declared* is for the agent name a chat runs, which a session finds by the
    file that declares it: when neither scope has a candidate, the user-level spec
    that declares *name* is read as a KAS session reads it (an app's agent is
    ``<app>--<name>.json`` declaring ``<name>``). No spec declaring it, one that
    cannot be read, or two that differ answer ``None``.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_sdk.agent_specs import AgentSpecUnreadable, load_agent_spec
    from kiro_crew.config.loader import default_project_dir
    from kiro_crew.config.paths import project_agents_dir

    if not _SAFE_NAME.fullmatch(name):
        return None
    # *project_dir*, when given, is the directory the session itself runs in.
    project = project_dir if project_dir is not None else default_project_dir(workspace)
    roots = [project_agents_dir(project)] if project else []
    roots.append(agent_mod.kiro_agents_dir_path())
    for root in roots:
        for suffix in (".json", ".md"):
            path = root / f"{name}{suffix}"
            if path.is_file() or path.is_symlink():
                if not agent_mod._spec_path_is_safe(path, root):
                    return None
                return agent_mod._read_spec_capped(path)
    if not declared:
        return None
    try:
        return load_agent_spec(roots[-1], name)
    except AgentSpecUnreadable:
        return None


def binding_has_mate_tools(binding: Any, member: str = "") -> bool:
    """Whether the crewmate *binding* (a ``config.agents`` row) has the mate tools.

    Read from the spec its sessions run (its private copy once enrolled). A spec
    that cannot be read answers True, keeping the wording every crewmate had
    before this check existed: the question only chooses text. A spec without the
    server still answers True for crewmate *member* when its chat runs on a backend
    that mounts the server into that chat (:mod:`kiro_crew.acp.member_goal_mount`,
    and on KAS :mod:`kiro_crew.acp.kas_member_goal_tools`).
    """
    name = getattr(binding, "kiro_agent", "")
    if not isinstance(name, str) or not name:
        return True
    try:
        spec = _read_template(name, getattr(binding, "workspace", "") or "")
    except Exception:
        logger.debug("spec for %r unreadable; keeping the Bot wording", name, exc_info=True)
        return True
    if spec is None or spec_has_mate_tools(spec):
        return True
    if not chat_lacks_goal_tools(name, spec):
        return False
    return bool(member) and _chat_mounts_mate_tools(spec, member)


def _chat_mounts_mate_tools(spec: dict, member: str) -> bool:
    """Whether crewmate *member*'s chat gains the server its *spec* lacks."""
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_ACP_CLIENT_SPAWNABLE,
        ACP_BACKENDS_MEMBER_PANEL,
    )
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mate_worker import crewmate_worker_backend

    entry = _server_entry(spec)
    if isinstance(entry, dict):
        from kiro_crew.mcp_cleanup import mcp_entry_is_muted

        if mcp_entry_is_muted(entry):
            return False
    from kiro_crew.agent_sdk import spec_withholds_server_whole

    # A spec that excludes the server whole keeps it out of the chat on every
    # backend (the mount withholds it; KAS applies the exclusion itself).
    if spec_withholds_server_whole(spec, MATE_SERVER):
        return False
    try:
        # The crewmate's chat and its worker run on the one backend it resolves to.
        backend = crewmate_worker_backend(KiroCrewConfig.load(), member)
    except Exception:
        logger.debug("backend for %r unreadable; no tools assumed", member, exc_info=True)
        return False
    if backend not in ACP_BACKENDS_MEMBER_PANEL:
        return False
    # A spec that declares ``"tools": []`` gets no member mount on a chat the client
    # composes (``AcpClient._member_mount_withheld``).
    tools = spec.get("tools")
    zero_tools = isinstance(tools, list) and not tools
    return not (zero_tools and backend in ACP_BACKENDS_ACP_CLIENT_SPAWNABLE)


def chat_lacks_goal_tools(agent: str, spec: Any) -> bool:
    """Whether a Bot's DM chat on *agent*, whose spec is *spec*, has no ``kirocrew-mate``.

    False for every agent Kiro Crew writes itself (``agent_files.OWNED_KIRO_AGENT_FILES``:
    the default agent, the conductors and the service agents, each built with the
    tool set it means to have), for a Bot's own file (the conductor runs that chat),
    and for a spec that already mounts the server. A spec that could not be read
    (``None``) lacks it. A spec that mutes it is answered by the mount's withholds.
    """
    from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES
    from kiro_crew.mate_worker import is_mate_owned_agent

    if not agent or f"{agent}.json" in OWNED_KIRO_AGENT_FILES:
        return False
    if is_mate_owned_agent(agent):
        return False
    return not (isinstance(spec, dict) and spec_has_mate_tools(spec))


def session_uses_mate_tools(agent: str | None, session_key: str | None) -> bool:
    """Whether a session of *agent* under *session_key* has a caller ``kirocrew-mate`` answers.

    Every tool of the server acts on the calling Bot and answers only a turn in that
    Bot's own dashboard thread (``dashboard.handlers.guide._resolve_agent_caller``,
    ``member_self._caller_member``). Only Kiro Crew's default agent is judged here, by
    positive identity, with ``None`` read as that agent as context assembly reads it: a
    session of it keyed as a Bot's thread (``is_member_session_key``, all three
    spellings) or as an app's turn for a Bot (``is_member_app_turn_key``) keeps the
    server, and any other session of it has no caller the tools would answer. Every
    other agent answers True, so its spec decides, as before. A key-less session
    (a pre-warmed one) answers False: a Bot's thread never takes a warm session.
    """
    default = AGENT_FILENAME.removesuffix(".json")
    if (agent or default) != default:
        return True
    from kiro_crew.members import is_member_app_turn_key, is_member_session_key

    return is_member_session_key(session_key) or is_member_app_turn_key(session_key)


def _names_mate_server(ref: Any) -> bool:
    """Whether a ``tools`` / ``allowedTools`` entry names the server or one of its tools."""
    return isinstance(ref, str) and (ref == _MATE_REF or ref.startswith(_MATE_REF + "/"))


def without_idle_mate_server(spec: Any, agent: str | None, session_key: str | None) -> Any:
    """*spec* without ``kirocrew-mate`` where :func:`session_uses_mate_tools` says no.

    The server's entry leaves ``mcpServers``, and its ``@`` refs leave ``tools`` and
    ``allowedTools`` with it, so the spec names nothing it does not declare. Pure: the
    caller's spec is not changed, and a spec this does not apply to is returned as is.
    """
    if not isinstance(spec, dict) or session_uses_mate_tools(agent, session_key):
        return spec
    servers = spec.get("mcpServers")
    servers = servers if isinstance(servers, dict) else {}
    declared = MATE_SERVER in servers
    refs = [
        key
        for key in ("tools", "allowedTools")
        if isinstance(spec.get(key), list) and any(_names_mate_server(t) for t in spec[key])
    ]
    if not declared and not refs:
        return spec
    out = dict(spec)
    if declared:
        out["mcpServers"] = {k: v for k, v in servers.items() if k != MATE_SERVER}
    for key in refs:
        out[key] = [t for t in spec[key] if not _names_mate_server(t)]
    return out


def without_idle_mate_elements(
    elements: list[dict[str, Any]], agent: str | None, session_key: str | None
) -> list[dict[str, Any]]:
    """A ``session/new`` server array (or its broker stubs) without ``kirocrew-mate``.

    The array half of :func:`without_idle_mate_server`, for a host that is handed its
    servers as elements: a pooled stub mounts its server whatever the spec holds, so
    the element goes too. Pure; the list is returned as is when the session keeps it.
    """
    if not elements or session_uses_mate_tools(agent, session_key):
        return elements
    return [e for e in elements if not (isinstance(e, dict) and e.get("name") == MATE_SERVER)]


def member_has_mate_tools(member: str) -> bool:
    """:func:`binding_has_mate_tools` for the configured crewmate *member*."""
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        binding = KiroCrewConfig.load().agents.get(member)
    except Exception:
        logger.debug("config unreadable; keeping the Bot wording", exc_info=True)
        return True
    return True if binding is None else binding_has_mate_tools(binding, member)


#: The built-ins that write a file, in kiro-cli's names: governance's write class
#: (``platform.governance.BUILTIN_TOOL_SCOPES`` files ``code`` there beside
#: ``fs_write``, since it edits files as well as shelling out). The shell is not
#: one: a template that mounts it with no writer (``kirocrew-conductor``) mounts it
#: for named scripts, and text that sent a crewmate there to keep a file would talk
#: it past that template's no-write property.
_FILE_WRITE_TOOLS = frozenset({"fs_write", "code"})
#: kiro-cli's short names for those tools, onto the name above (``write``), taken
#: from the shared alias table so a new spelling of a writer counts here too.
#: ``test_member_briefing_file_tools`` joins ``_FILE_WRITE_TOOLS`` with governance,
#: so a writer added there fails the test instead of reading as no writer here.
_FILE_WRITE_ALIASES: dict[str, str] = {
    alias: name for alias, name in KIRO_TOOL_ALIASES.items() if name in _FILE_WRITE_TOOLS
}
#: ``tools`` entries that mount every built-in, the file writers with them.
_ALL_BUILTINS = frozenset({"*", "@builtin"})


def _named_tools(value: Any) -> list[str]:
    """The string entries of a ``tools``-shaped list, a writer's alias folded onto it."""
    if not isinstance(value, list):
        return []
    return [_FILE_WRITE_ALIASES.get(t, t) for t in value if isinstance(t, str)]


def spec_has_file_write(spec: Any) -> bool:
    """Whether *spec* mounts a built-in that writes files.

    Read the way :func:`kiro_crew.agent_sdk.tool_search.spec_grants_tool_search`
    reads a spec: ``"*"`` (the whole ``tools`` value or an entry) and ``@builtin``
    mount every built-in, otherwise a writer must be named, and ``excludedTools`` is
    subtracted afterwards, where only a listed ``"*"`` removes everything. A name
    mounts, and an exclusion withholds, what the shared KAS readings say it does
    (``platform.tool_names``): ``fs_write`` brings ``str_replace`` and ``fs_append``,
    so a spec written in KAS ids counts too. An absent or malformed ``tools`` mounts
    nothing, which is what the KAS projection sends.
    """
    if not isinstance(spec, dict):
        return False
    excluded = _named_tools(spec.get("excludedTools"))
    if "*" in excluded:
        return False
    writers = set(expand_kiro_cli_tool_names(sorted(_FILE_WRITE_TOOLS)))
    tools = spec.get("tools")
    entries = ["*"] if tools == "*" else _named_tools(tools)
    mounted = (
        writers if _ALL_BUILTINS.intersection(entries) else set(expand_kiro_cli_tool_names(entries))
    )
    return bool((mounted & writers) - set(expand_kiro_cli_tool_exclusions(excluded)))


def binding_has_file_write(binding: Any) -> bool:
    """Whether the crewmate *binding*'s sessions mount a built-in that writes files.

    Read through the resolver :func:`binding_has_mate_tools` uses, from the spec
    the sessions run: a row that binds no template runs the default one, as
    :func:`kiro_crew.config.loader.member_template_id` says. A spec that cannot be
    read answers True, keeping the briefing wording every crewmate had before this
    check existed.
    """
    name = getattr(binding, "kiro_agent", "")
    if not isinstance(name, str):
        return True
    name = name or Path(AGENT_FILENAME).stem
    try:
        spec = _read_template(name, getattr(binding, "workspace", "") or "")
    except Exception:
        logger.debug("spec for %r unreadable; keeping the file-tools wording", name, exc_info=True)
        return True
    return True if spec is None else spec_has_file_write(spec)


#: The work-ledger server a conductor tracks dispatched work through.
WORK_SERVER = "kirocrew-work"


def spec_selects_tool(spec: Any, server: str, tool: str) -> bool:
    """Whether *spec* mounts *server* with its *tool* selected.

    Mounted means the server entry is present and not muted, the spec does not
    withhold the server whole (``agent_sdk.spec_withholds_server_whole``; a session
    mutes such a server), ``tools`` names the
    server, *tool* itself or ``*``, and neither ``excludedTools`` nor the entry's
    ``disabledTools`` withholds *tool* (``excludedTools`` may not name the server
    either). ``allowedTools`` is not read: a governance ceiling that withholds the
    tool leaves it mounted and asking for approval (owner decision in
    docs/decisions, case N1).
    """
    from kiro_crew.agent_sdk import spec_withholds_server_whole
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    if not isinstance(spec, dict):
        return False
    servers = spec.get("mcpServers")
    entry = servers.get(server) if isinstance(servers, dict) else None
    if not isinstance(entry, dict) or mcp_entry_is_muted(entry):
        return False
    if spec_withholds_server_whole(spec, server):
        return False
    names = (f"@{server}", f"@{server}/{tool}")
    refs = ("*", *names)
    tools = spec.get("tools")
    entries = ["*"] if tools == "*" else tools
    if not isinstance(entries, list) or not any(t in refs for t in entries if isinstance(t, str)):
        return False
    # Both withholding lists take glob patterns (``learn_*``), as the engine reads
    # them, so an entry is matched as a pattern, not as a literal name.
    if _withholds(spec.get("excludedTools"), names):
        return False
    # A per-tool switch-off on the entry takes the tool out of the session (KAS
    # projects it into ``excludedTools``), unlike a ceiling, which only gates it.
    return not _withholds(entry.get("disabledTools"), (tool,))


def _withholds(entries: Any, names: tuple[str, ...]) -> bool:
    """Whether a glob entry of the *entries* list matches any of *names*.

    ``fnmatchcase``, as ``acp.kas_subagent_targets`` matches the same lists: a
    ``[`` is the engine's own character, not a set, so it is escaped first.
    """
    if not isinstance(entries, list):
        return False
    return any(
        fnmatch.fnmatchcase(name, entry.replace("[", "[[]"))
        for entry in entries
        if isinstance(entry, str)
        for name in names
    )


def spec_has_ledger_tools(spec: Any) -> bool:
    """Whether *spec* mounts ``kirocrew-work`` with ``work_ledger_record`` selected.

    The record verb itself must be selected (:func:`spec_selects_tool`): a spec
    naming only another ledger tool (``work_ledger_read``) cannot open or bind the
    items the tracking and patrol text teaches.
    """
    return spec_selects_tool(spec, WORK_SERVER, "work_ledger_record")


def _chat_spec(binding: Any) -> dict | None:
    """The spec the crewmate *binding*'s own chat runs, or ``None`` when unreadable.

    A crewmate on its own file chats on the mate conductor, read from
    ``~/.kiro/mates/agents/`` where its installer writes it; any other binding
    chats on the template it names (:func:`kiro_crew.mate_worker.member_chat_agent`).
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_files import MATE_CONDUCTOR_AGENT_FILENAME
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, member_chat_agent

    bound = getattr(binding, "kiro_agent", "")
    if not isinstance(bound, str):
        return None
    name = member_chat_agent(bound or Path(AGENT_FILENAME).stem)
    if name != MATE_CONDUCTOR_AGENT:
        return _read_template(name, getattr(binding, "workspace", "") or "", declared=True)
    root = paths_mod.mate_agents_dir()
    path = root / MATE_CONDUCTOR_AGENT_FILENAME
    if not path.is_file() or not agent_mod._spec_path_is_safe(path, root):
        return None
    return agent_mod._read_spec_capped(path)


#: Why a crewmate's own chat is not taught the ledger (:func:`binding_ledger_off_reason`).
LEDGER_OFF_UNREADABLE = "unreadable"
LEDGER_OFF_CONFIG = "config"


def binding_ledger_off_reason(binding: Any) -> str:
    """Why the crewmate *binding*'s own chat cannot track work in a ledger, ``""`` when it can.

    :data:`LEDGER_OFF_UNREADABLE` when the spec that chat runs is missing, unsafe or
    unreadable; :data:`LEDGER_OFF_CONFIG` when it reads but does not mount the ledger
    (:func:`spec_has_ledger_tools`). Both fail closed: the chat keeps the no-ledger
    wording and says why (owner decision in docs/decisions, cases N3 and N4).
    """
    if binding is None:
        return LEDGER_OFF_UNREADABLE
    try:
        spec = _chat_spec(binding)
    except Exception:
        logger.debug("chat spec unreadable; keeping the no-ledger wording", exc_info=True)
        return LEDGER_OFF_UNREADABLE
    if not isinstance(spec, dict):
        return LEDGER_OFF_UNREADABLE
    return "" if spec_has_ledger_tools(spec) else LEDGER_OFF_CONFIG


def binding_has_ledger_tools(binding: Any) -> bool:
    """Whether the crewmate *binding*'s own chat can track work in a ledger.

    :func:`spec_has_ledger_tools` over the spec that chat runs; an unreadable spec
    answers False (:func:`binding_ledger_off_reason`).
    """
    return not binding_ledger_off_reason(binding)


def member_has_ledger_tools(member: str) -> bool:
    """:func:`binding_has_ledger_tools` for the configured crewmate *member*; False
    when the config is unreadable, as an unreadable spec is. Blocking IO."""
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        binding = KiroCrewConfig.load().agents.get(member)
    except Exception:
        logger.debug("config unreadable; keeping the no-ledger wording", exc_info=True)
        return False
    return binding_has_ledger_tools(binding)


#: The server that carries ``learn_add``, the tool a crewmate saves a lesson with.
LESSON_SERVER = "kirocrew-core"


def member_has_learn_tool(member: str) -> bool:
    """Whether the configured crewmate *member*'s own chat mounts ``learn_add``.

    :func:`spec_selects_tool` over the spec that chat runs. An unreadable config or
    spec answers False, so a prompt that would ask for a lesson asks for none.
    Blocking IO.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        binding = KiroCrewConfig.load().agents.get(member)
        spec = _chat_spec(binding) if binding is not None else None
    except Exception:
        logger.debug("chat spec unreadable; asking for no lesson", exc_info=True)
        return False
    return spec_selects_tool(spec, LESSON_SERVER, "learn_add")


def member_can_read_ledger(member: str) -> bool:
    """Whether the configured crewmate *member*'s own chat mounts ``work_ledger_read``.

    :func:`spec_selects_tool` over the spec that chat runs. An unreadable config or
    spec answers False, so a prompt that would ask for a read of the board asks for
    none. Blocking IO.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        binding = KiroCrewConfig.load().agents.get(member)
        spec = _chat_spec(binding) if binding is not None else None
    except Exception:
        logger.debug("chat spec unreadable; asking for no board read", exc_info=True)
        return False
    return spec_selects_tool(spec, WORK_SERVER, "work_ledger_read")


def member_has_page_tools(member: str) -> bool:
    """Whether the configured crewmate *member*'s own chat gets ``kirocrew-panel`` (its
    ``dashboard_save`` and ``dashboard_apply``): the gateway mounts it on each member
    session unless the operator switched it off for that agent, whole or one tool
    (``runtime_session_setup._mount_member_panel``'s withholds; ``agent.crew_panel``
    is the caller's). An unreadable config answers False. Blocking IO."""
    from kiro_crew.agent_sdk.agent_specs import (
        disabled_tools_for,
        session_mcp_server_is_disabled,
    )
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.members import MEMBER_PANEL_SERVER

    try:
        binding = KiroCrewConfig.load().agents.get(member)
        agent = getattr(binding, "kiro_agent", "") or member
        if binding is None or session_mcp_server_is_disabled(MEMBER_PANEL_SERVER, agent):
            return False
        narrowed = disabled_tools_for(agent)
    except Exception:
        logger.debug("panel switch unreadable; no page-tools step", exc_info=True)
        return False
    return all(server != MEMBER_PANEL_SERVER for server, _tool in narrowed)


def grant_mate_tools_to_new_member(
    member: str,
    *,
    catalog: Callable[[str], dict[str, str]] | None = None,
) -> str:
    """The mate-tools outcome for the just-created crewmate *member*. Never raises.

    ``platform_provided`` for a crewmate on its own file: the gateway supplies
    the server, so nothing is written. ``mate_file_missing`` when the eager copy
    did not land, ``default_template`` and ``not_a_member`` as named.
    """
    try:
        return _grant(member)
    except Exception:
        logger.warning("Bot tools were not added to new Bot %r", member, exc_info=True)
        return FAILED


def _grant(member: str) -> str:
    """The outcome for crewmate *member*; writes nothing to its own file."""
    from kiro_crew.agent_files import AGENT_FILENAME
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
    from kiro_crew.mate_config import has_mate_config

    _invalidate_config_cache()
    binding = KiroCrewConfig.load().agents.get(member)
    if binding is None or member == "default":
        return NOT_A_MEMBER
    if binding.kiro_agent == Path(AGENT_FILENAME).stem:
        return DEFAULT_TEMPLATE
    # The eager copy must have run first and repointed the binding at the mate
    # id. If it did not (its best-effort copy failed), there is no owned file to
    # edit; leave the shared pointer as-is rather than minting one here.
    if binding.kiro_agent != member or not has_mate_config(member):
        return MATE_FILE_MISSING
    # A crewmate on its own file chats on the conductor, which the gateway
    # builds with ``kirocrew-mate`` whatever the template carried, and its file
    # only extends the worker, whose base declares the server and always wins.
    # So nothing is written: an entry here could only be an override with no
    # transport, which a session that ran the file would wait on and never start.
    return PLATFORM_PROVIDED
