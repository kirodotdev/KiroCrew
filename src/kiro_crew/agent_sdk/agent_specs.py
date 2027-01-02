"""Read a Crew agent spec from application code without importing the ACP layer.

The crewmate modules (``mate_config``, ``mate_worker``, ``mate_worker_kit``,
``mate_capability_catalog``, ``mate_config_migration``, and the heartbeat's ``goal_reminder``) read
custom-agent specs the way a session would: the hardened reader in
``acp.kas_agents`` and the per-session MCP switch-off in ``acp.session_mcp``.
The shared execution-prompt reader (``context_assembly.agent_spec``) takes KAS's
prompt spelling, ``file://`` expansion and path check here too, the dashboard's
unread-prompt notice its wording and backend gate, and a script cron's MCP client
(``cron_script_mcp``) reads how KAS's header bridge dials a remote entry, and a channel
turn's spec-hook gate (``channel_spec_hooks``) asks whether its read finds a spec. The
Crew API's read of a Bot's servers (``dashboard.crew_api_owner_bot_mcp``) shows an
app's server as a session would start it.
Application code may not import ``kiro_crew.acp``
(``scripts/check_agent_sdk_boundary.py``), so this module is the one seam they
reach those reads through.

It translates rather than re-exports: a spec the reader refuses raises
:class:`AgentSpecUnreadable` here, not the ACP layer's
``KasAgentTranslationError``, so a consumer holds no ACP class. Every ACP import
is made at call time, both because ``kiro_crew.acp`` imports back into
``agent_sdk`` at load time and so that a test patching the ACP function on its
own module is seen here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping


class AgentSpecUnreadable(ValueError):
    """An agent spec exists in a form the reader refuses, or is missing.

    The message is the reader's own, so a caller can quote it unchanged.
    """


def load_agent_spec(
    agents_dir: Path, agent_id: str, *, read_from: list[Path] | None = None
) -> dict[str, Any]:
    """*agent_id*'s spec in *agents_dir*, as a copy the caller owns. Blocking.

    The same read a KAS session runs (``acp.kas_agents.load_agent_spec``: a spec
    declaring ``name == agent_id`` wins over the file named for it). *read_from*, when
    given, gets the path of the file it was read from. Raises
    :class:`AgentSpecUnreadable` when there is no readable spec.
    """
    from kiro_crew.acp import kas_agents

    try:
        return kas_agents.load_agent_spec(agents_dir, agent_id, read_from=read_from)
    except kas_agents.KasAgentTranslationError as exc:
        raise AgentSpecUnreadable(str(exc)) from exc


def resolve_prompt(spec: dict[str, Any], *, agent_id: str, agents_dir: Path) -> str:
    """*spec*'s prompt as literal text, reading a ``file://`` prompt. Blocking.

    ``acp.kas_agents.resolve_prompt``: a relative path is anchored to
    *agents_dir*, and a prompt-less spec answers the KAS fallback text. Raises
    :class:`AgentSpecUnreadable` when the prompt cannot be read.
    """
    from kiro_crew.acp import kas_agents

    try:
        return kas_agents.resolve_prompt(spec, agent_id=agent_id, agents_dir=agents_dir)
    except kas_agents.KasAgentTranslationError as exc:
        raise AgentSpecUnreadable(str(exc)) from exc


def spec_prompt(spec: dict[str, Any]) -> Any:
    """*spec*'s prompt as written: ``prompt``, else kiro-cli's ``systemPrompt`` (``acp.kas_prompt``)."""
    from kiro_crew.acp import kas_prompt

    return kas_prompt.spec_prompt(spec)


def expand_prompt_ref(ref: str) -> Path:
    """A ``file://`` prompt *ref* with ``$VAR`` and ``~`` expanded as KAS expands them, unresolved.

    ``acp.kas_prompt.expand_prompt_ref``; raises ``RuntimeError`` for ``~nosuchuser``.
    """
    from kiro_crew.acp import kas_prompt

    return kas_prompt.expand_prompt_ref(ref)


def is_unsafe_prompt_path(path: Path, handed: Path | None = None) -> bool:
    """Whether the RESOLVED *path* may not be inlined into a prompt (``acp.kas_prompt_paths``)."""
    from kiro_crew.acp import kas_prompt_paths

    return kas_prompt_paths.is_unsafe_prompt_path(path, handed)


def prompt_unread_notice(agent: str, paths: list[Path]) -> str:
    """The session-start notice for a ``file://`` prompt the session runs without (``acp.kas_prompt``)."""
    from kiro_crew.acp import kas_prompt

    return kas_prompt.prompt_unread_notice(agent, paths)


def prompt_only_in_context_block(provider: object) -> bool:
    """Whether *provider*'s harness gets a custom agent's prompt from the ``[AGENT SYSTEM PROMPT]`` block alone.

    True for a ``mirror`` projection, whose mirror rules ``prompt`` withheld, and a
    ``broker-only`` one (pi), which is handed no spec. False for ``native`` (kiro-cli
    reads the spec's prompt itself), ``external`` (KAS is sent the prompt in its wire
    spec and names an unread file itself) and a backend whose declaration
    ``backend_mcp_ability`` cannot read, about which nothing is established.
    """
    from kiro_crew.agent_sdk.backend_mcp_ability import ability_for
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    projection = ability_for(capabilities_of(provider).backend).projection
    return projection in ("mirror", "broker-only")


def agent_spec_absent(agents_dir: Path, agent_id: str) -> bool:
    """Whether *agents_dir* holds no spec at all for *agent_id*. Blocking.

    A spec that exists but cannot be read is NOT absent. Raises ``OSError`` when
    the directory cannot be scanned (``acp.kas_agents.agent_spec_absent``).
    """
    from kiro_crew.acp import kas_agents

    return kas_agents.agent_spec_absent(agents_dir, agent_id)


def turn_spec_declared(provider: object, agent: str) -> bool:
    """Whether the spec read a turn on *provider* makes for *agent*'s hooks finds one. Blocking.

    The read ``spec_hooks.turn_spec_hooks`` makes: a crewmate session's merged spec,
    a trusted checkout spec, the user level, then on KAS the crewmate file the session
    is handed or a consented folder agent. A spec that exists but cannot be read
    answers ``True``; that read refuses on it.
    """
    from kiro_crew.agent_sdk import spec_hooks

    try:
        spec = spec_hooks._agent_spec(
            agent,
            spec_hooks.spec_project_dir(provider),
            spec_hooks.provider_session_key(provider),
            kas_checkout=spec_hooks.kas_hook_checkout(provider),
            kas_folder=spec_hooks.kas_session_folder(provider),
        )
    except Exception:  # noqa: BLE001 - the turn's own read fails closed on it
        return True
    return bool(spec)


def spec_opts_out_of_server(spec: dict[str, Any], server: str) -> bool:
    """Whether *spec* itself withholds *server* whole (``acp.default_crew_servers.opted_out``).

    With none of the bounds past which ``agent_sdk.spec_withholds_server_whole`` answers
    yes for every server.
    """
    from kiro_crew.acp.default_crew_servers import opted_out

    return opted_out(spec, server)


def session_mcp_server_is_disabled(
    name: str, agent: str | None, *, work_dir: str | Path | None = None, session_key: str = ""
) -> bool:
    """Whether MCP server *name* is switched off whole for a session as *agent*.

    ``acp.session_mcp.session_mcp_server_is_disabled``: blocking, and never
    raises (an unreadable source switches nothing off). *work_dir* is the checkout
    the agent's spec is read from, and *session_key* the session, so a crewmate's
    worker is read from the spec built for it, as that reader takes them.
    """
    from kiro_crew.acp import session_mcp

    return session_mcp.session_mcp_server_is_disabled(
        name, agent, work_dir=work_dir, session_key=session_key
    )


def disabled_tools_for(agent: str | None) -> frozenset[tuple[str, str]]:
    """The ``(server, tool)`` pairs switched off for a session as *agent*:
    ``acp.session_mcp.session_mcp_disabled_tools``. Blocking."""
    from kiro_crew.acp import session_mcp

    return session_mcp.session_mcp_disabled_tools(agent)


def started_server(name: str, entry: Any) -> dict[str, Any] | None:
    """What a session starts for the ``mcpServers`` *entry*, or ``None`` when it starts nothing.

    ``acp.session_mcp.acp_server_element``, the launch's own reading of an entry written by
    hand, with ``env`` and ``headers`` given back as maps. The launch reads arguments that
    are not a list as none, and a number as its text, so a caller that shows a server says
    what runs.
    """
    from kiro_crew.acp import session_mcp

    element = session_mcp.acp_server_element(name, entry)
    if element is None:
        return None
    return {
        key: {pair["name"]: pair["value"] for pair in value} if key in ("env", "headers") else value
        for key, value in element.items()
        if key != "name"
    }


def switched_off_tools(spec: dict[str, Any] | None) -> frozenset[tuple[str, str]]:
    """The ``(server, tool)`` pairs switched off in *spec* or the global MCP settings.

    ``acp.session_mcp.session_mcp_disabled_tools`` for a caller that has already
    parsed its spec, so it reads switched-off tools as a chat session does.
    Blocking, and never raises.
    """
    from kiro_crew.acp import session_mcp

    return session_mcp.session_mcp_disabled_tools(None, spec=spec)


def unusable_disabled_tools(spec: dict[str, Any]) -> list[str]:
    """Launched servers in *spec* whose ``disabledTools`` is set but malformed, sorted.

    ``acp.kas_tool_limits.disabled_tool_exclusions``'s refusal list: a value that is
    not a list of non-blank tool names carries no restriction, so a caller refuses
    the server rather than launch it whole. Never raises.
    """
    from kiro_crew.acp import kas_tool_limits

    return kas_tool_limits.disabled_tool_exclusions(spec)[1]


def global_mcp_servers() -> dict[str, Any]:
    """The ``mcpServers`` map of the user's global Kiro MCP settings, ``{}`` when unread.

    ``acp.session_mcp._global_settings``, the file the dashboard's switch-offs land
    in for a server a spec does not own. Blocking, and never raises.
    """
    from kiro_crew.acp import session_mcp

    servers = session_mcp._global_settings().get("mcpServers")
    return servers if isinstance(servers, dict) else {}


def authored_spec_is_toolless(agent: str, work_dir: Any = None) -> bool:
    """Whether the spec *agent* resolves to in *work_dir* mounts nothing. Blocking.

    ``acp.client_mcp_array.authored_agent_spec_is_toolless``: project level
    first, then user level, judged by ``spec_is_toolless``. Fails closed.
    """
    from kiro_crew.acp import client_mcp_array

    return client_mcp_array.authored_agent_spec_is_toolless(agent, work_dir)


def session_spec_declares_zero_tools(
    agent: str, runtime: Any, *, authored_before_spawn: bool
) -> bool:
    """Whether a session opened as *agent* on *runtime* runs a spec that mounts nothing.

    ``acp.client_mcp_array.effective_spec_declares_zero_tools``, the post-start
    read a client takes of its own agent, taken for *agent* in *runtime*'s work
    directory and projection: a shared process runs other agents' sessions too.
    Blocking; fails closed.
    """
    from types import SimpleNamespace

    from kiro_crew.acp import client_mcp_array

    served = SimpleNamespace(
        _agent=agent,
        _work_dir=getattr(runtime, "_work_dir", None),
        _native_skill_projection=getattr(runtime, "_native_skill_projection", None),
        _acp_backend=getattr(runtime, "acp_backend", ""),
    )
    return client_mcp_array.effective_spec_declares_zero_tools(
        served,  # type: ignore[arg-type]
        authored_before_spawn=authored_before_spawn,
    )


def authored_spec_toolless_verdict(
    agent: str, work_dir: Any = None, *, backend: str | None = None
) -> bool | None:
    """Like :func:`authored_spec_is_toolless`, but ``None`` when no spec exists. Blocking.

    *backend* is the backend the caller's session starts on. On KAS the background
    helper is judged as KAS is sent it, Crew's own template, without reading a file
    (``client_mcp_array.kas_lite_spec_is_toolless``); any other backend, or no
    backend, judges the file as the harness loads it.

    ``False`` means a spec exists and it mounts something, or it exists and the
    reader will not answer for it: two specs declaring the name (ambiguous), a
    resolved spec the hardened reader refuses, or an ``<agent>.json`` /
    ``<agent>.md`` that is hardlinked, symlinked, oversized or unparsable. Each is
    still something the harness may load, so a caller refuses it before starting
    a session. ``None`` is kept for no file claiming the name, by filename or by
    declared name, in the user-level or project agents directory; that is left to
    the caller's post-start confirmation.
    """
    import os

    from kiro_crew.acp import client_mcp_array, session_mcp
    from kiro_crew.agent import agent_spec_path, kiro_agents_dir_path
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_spec_format import agent_spec_candidates
    from kiro_crew.config.paths import project_agents_dir

    if backend == ACP_BACKEND_KAS:
        # Judged before any file is read: KAS is sent Crew's own template for the
        # background helper, so a missing, unreadable or edited file changes nothing.
        sent = client_mcp_array.kas_lite_spec_is_toolless(agent, work_dir)
        if sent is not None:
            return sent
    spec = session_mcp.agent_spec_snapshot(agent, work_dir=work_dir)
    if spec is not None:
        return client_mcp_array.spec_is_toolless(spec)
    try:
        if agent_spec_path(agent) is not None:
            return False
    except ValueError:
        return False
    if session_mcp._project_spec_path_for(agent, work_dir) is not None:
        return False
    dirs = [kiro_agents_dir_path()]
    if work_dir:
        dirs.append(project_agents_dir(work_dir))
    present = any(
        os.path.lexists(candidate)
        for directory in dirs
        for candidate in agent_spec_candidates(directory, agent)
    )
    return False if present else None


def sweep_kas_launch_snapshots(boot_time: float) -> bool:
    """Remove the KAS MCP launch snapshots last written a week before *boot_time*.

    ``acp.kas_env_launch.sweep_stale``: the gateway's boot path starts it once,
    on a background task, with the time it took after the previous run's agent
    processes were ended. Blocking file I/O.

    Skipped, and ``False`` returned, while ``kiro_session_pids.txt`` still names
    another owner process: every KAS runtime records itself there under the pid
    of the process that started it (a gateway or a ``kirocrew chat`` CLI on the
    same data home), and ``cleanup_orphaned_sessions`` has already removed every
    entry it could confirm dead, so an owner left there may still run a session
    whose launcher reads a snapshot this sweep would delete. This process's own
    entries do not count. An unreadable ledger raises, so the caller skips too.
    """
    import os

    from kiro_crew.acp import kas_env_launch
    from kiro_crew.session_pid import retained_gateway_pids

    others = retained_gateway_pids() - {os.getpid()}
    if others:
        import logging

        logging.getLogger(__name__).info(
            "KAS launch snapshot sweep skipped: %d other owner process(es) still hold "
            "agent runtimes on this data home",
            len(others),
        )
        return False
    kas_env_launch.sweep_stale(boot_time)
    return True


def spec_grants(spec: dict[str, Any], *, audit: bool = True) -> set[str]:
    """The ``allowedTools`` entries and governed ``autoApprove`` refs of *spec*.

    *audit* False is for a reader that only asks and projects nothing."""
    from kiro_crew.acp.kas_auto_approve import auto_approve_refs

    allowed = spec.get("allowedTools")
    listed = allowed if isinstance(allowed, list) else []
    return {e for e in listed if isinstance(e, str)} | set(auto_approve_refs(spec, audit=audit))


def session_spec_grants(agent: str) -> set[str] | None:
    """:func:`spec_grants` of *agent*'s user-level spec, or ``None`` when none
    reads. Blocking.

    A project checkout's spec is never read: a cloned repository could plant one
    that grants what the session's own spec withholds."""
    from kiro_crew.acp import session_mcp

    spec = session_mcp.agent_spec_snapshot(agent, work_dir=None)
    if not isinstance(spec, dict):
        return None
    return spec_grants(spec)


_SESSION_VERB = "@kirocrew-dashboard/session_"


def creates_without_send(grants: Iterable[str]) -> bool:
    """Whether *grants* auto-approve ``session_create`` and not ``session_send``.

    The one reading of that fact. The first-message gate refuses a seeded create
    on it (``message_needs_send_approval``), and the spec writer states it in the
    prompt of the agent it is true of (``auto_approve.govern_spec``), so the two
    cannot disagree. Create over-matches (a wider read refuses more); send must
    be a grant kiro-cli itself honours, or the seed would skip a prompt it still
    shows.
    """
    from kiro_crew.agent_sdk.mcp_refs import entry_grants, entry_reaches

    entries = tuple(grants)
    create = any(entry_reaches(e.strip(), _SESSION_VERB + "create") for e in entries)
    send = any(entry_grants(e, _SESSION_VERB + "send") for e in entries)
    return create and not send


def deferred_call_arguments(params: Any, server: str, tool: str) -> tuple[Any, bool]:
    """``(arguments the server receives, readable)`` for a permission request's input.

    A KAS Tool Search call arrives as ``{"tool_id": "<server>::<tool>", "arguments":
    {...}}`` (``_meta`` beside them allowed); the server gets only the inner
    arguments. The permission gate's own reading, so callers judge the same thing.
    """
    from kiro_crew.acp._dispatch import _workspace_call_arguments

    return _workspace_call_arguments(params, server, tool)


def engine_tool_tags() -> frozenset[str]:
    """The names after ``@`` in a ``tools`` entry that the engine reads as its own tag,
    never as an MCP server (``acp.kas_engine_subagent_target``)."""
    from kiro_crew.acp import kas_engine_subagent_target

    return kas_engine_subagent_target._ENGINE_TAGS


def remote_bridge_url(url: str) -> str:
    """*url* as KAS's header bridge dials it: a plain ``http`` loopback host in its
    canonical spelling, userinfo dropped (``acp.kas_env_launch.bridge_url``)."""
    from kiro_crew.acp import kas_env_launch

    return kas_env_launch.bridge_url(url)


def remote_bridgeable(entry: Mapping[str, Any]) -> bool:
    """Whether KAS's header bridge dials this remote entry (``acp.kas_env_launch.bridgeable``)."""
    from kiro_crew.acp import kas_env_launch

    return kas_env_launch.bridgeable(entry)


def kas_accepts_remote_url(url: str) -> bool:
    """Whether KAS opens *url* itself (``acp.kas_env_launch.kas_accepts_url``)."""
    from kiro_crew.acp import kas_env_launch

    return kas_env_launch.kas_accepts_url(url)


def plain_http_headers_refused(url: str) -> bool:
    """Whether headers bound for *url* are refused because they would travel in
    cleartext: a plain ``http`` url to a host KAS does not accept (not loopback),
    while the operator's ``agent.kas_refuse_plain_http_mcp_headers`` opt-in is on
    (``acp.kas_env_launch.refuses_plain_http_headers``, off by default)."""
    from kiro_crew.acp import kas_env_launch

    return (
        url.strip().lower().startswith("http://")
        and not kas_env_launch.kas_accepts_url(url)
        and kas_env_launch.refuses_plain_http_headers()
    )


def declares_session_label(entry: Any) -> bool:
    """Whether an MCP server *entry* opts into the per-session label (only a literal ``true``).

    The gateway's declaration census (``mcp_gateway.folder_use``) reads the opt-in
    the way every harness does (``acp.session_label``), so an opted-in server is
    never pooled: a shared backend could carry no session's label.
    """
    from kiro_crew.acp.session_label import declares_session_label as _declares

    return _declares(entry)


def stamp_session_label(entry: dict[str, Any], label: str) -> dict[str, Any]:
    """*entry* (an MCP server entry the caller owns) carrying *label* as its session label.

    Drops the session-label marker and sets the label env var, the same spelling
    every harness hands a server (``acp.session_label``). Mutates and returns *entry*.
    """
    from kiro_crew.acp.session_label import SESSION_LABEL_ENV, SESSION_LABEL_MARKER

    entry.pop(SESSION_LABEL_MARKER, None)
    env = entry.get("env")
    entry["env"] = {**(env if isinstance(env, dict) else {}), SESSION_LABEL_ENV: label}
    return entry
