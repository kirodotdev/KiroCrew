"""Claude Code's agent-config mirror (``claude-agent-acp``).

The only backend that needs BOTH faces:

* **Wire** — MCP servers arrive as the ``mcpServers`` parameter of
  ``session/new`` / ``session/load``. The adapter reads no agent file, so that
  array is the only channel Crew has onto the session's MCP surface (the harness
  mounts its own user- and project-scope ``mcpServers`` and plugins beside it):
  empty means the harness works and every Crew tool is absent, with no error.
* **File** — ``<work_dir>/.claude/settings.local.json``, which the adapter loads
  itself, carries the model allowlist, the permission mode and the deny rules
  derived from ``disabledTools``. The pinned model is pushed live, never written.

The translation itself lives in :mod:`kiro_crew.acp.session_mcp` (spec entry ->
array element, ``tools`` allowlist, registry filter) and in ``AcpClient``'s
settings writer. This module is the mirror: it declares what happens to every
concern and routes the two faces. That split matches KAS, where
:mod:`kiro_crew.acp.kas_permissions` stays beside the mirror as its translation
helper rather than being inlined into it.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any, Mapping

from kiro_crew.acp.mcp_session_report import WITHHELD_SETTINGS_UNGOVERNED
from kiro_crew.acp.session_mcp import session_mcp_projection
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
)
from kiro_crew.agent_sdk.claude_worker_tools import (
    claude_agent_builtin_tools,
    claude_worker_builtin_tools,
)
from kiro_crew.providers.mirrors.base import (
    RESOURCES_NO_READER,
    TOOLS_SETTINGS_GATE_CHANNEL,
    AgentConfigMirror,
    Concern,
    Disposition,
    Ruling,
    SessionProjection,
)

logger = logging.getLogger(__name__)

_D = Disposition


class ClaudeCodeMirror(AgentConfigMirror):
    """Projects the agent spec onto claude-agent-acp."""

    backend = ACP_BACKEND_CLAUDE

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new + session/load mcpServers array, translated by "
                "acp.session_mcp.session_mcp_servers, with the shared gateway's "
                "pooled broker stubs placed HERE beside the translation so one "
                "withhold rule covers both halves of the array -- codex parity. "
                "The adapter reads no agent file, so this array is the only channel "
                "Crew has onto the session's MCP surface. Delivered ONLY when Crew governs "
                "settings.local.json -- authored it, verified it is a sibling "
                "session's byte-identical seed, or left a project-owned one out of "
                "the session's setting sources: that file is this backend's "
                "permission surface, and a tool Crew cannot gate must not be "
                "handed to the session at all -- stubs included, since a stub is "
                "the same server under the same name",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "`tools` is not sent; it is applied HERE as the allowlist deciding "
                "which servers enter the array -- the translated half AND the "
                "pooled broker stubs, from the same parse, because the gateway "
                "overlay is written per agent from the global settings file too "
                "and can carry a stub for a server this agent never references. A "
                "missing or non-list `tools` is an empty allowlist, matching "
                "kiro-cli, which mounts a server only when tools names it. "
                "Residual asymmetry: an `@server/tool` grant narrows to one tool "
                "on kiro-cli but mounts the whole server here, because the tool "
                "set is not knowable without connecting",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "`mcpServers.<name>.disabledTools` becomes permissions.deny rules "
                "(`mcp__<server>__<tool>`) in settings.local.json. It cannot ride "
                "along in the mcpServers array, and dropping a restriction while "
                "still forwarding the server it narrows would widen the surface. "
                "An `excludedTools` entry `@builtin/<Name>` naming a Claude Code "
                "built-in as Claude Code spells it (a plain name starting with a "
                "capital letter) becomes a bare "
                "`<Name>` rule there",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "translating autoApprove would pre-approve a call inside the "
                "adapter, which then never calls back to the host — so it would "
                "skip Crew's permission gate, governance ceiling and SEL audit. "
                "Every MCP call must reach the host gate",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "settings.local.json `model` when the session pinned one and the "
                "provider-advertised model cache is warm (omitted, with "
                "availableModels, on a cold cache), plus the "
                "session/set_config_option verb. DEFAULT_MODEL ('auto') is omitted "
                "so the adapter takes the user's own model setting",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.DELIVERED,
                "settings.local.json `availableModels` from "
                "model_registry.seed_available_models: the provider-advertised ids, "
                "never the static registry. The key is written only when that cache "
                "is warm AND another settings source (user, project or managed) "
                "defines availableModels, since a specific id disables the family "
                "alias wildcard; otherwise it is omitted. Not "
                "cosmetic: the adapter merges availableModels across every settings "
                "source, so a user ~/.claude carrying a short list collapses a "
                "versioned [1m] id back to the 200K window",
            ),
            Concern.PERMISSION_MODE: Ruling(
                _D.DELIVERED,
                "settings.local.json permissions.defaultMode when the session asked "
                "for one; otherwise default, unless another settings file picks the "
                "mode (then omitted and the session starts in that file's mode), "
                "and with KIROCREW_CC_PIN_INHERITED_MODE "
                "on, a session carrying Crew's tools then has its starting mode read "
                "back and pinned off auto or bypassPermissions "
                "(_pin_claude_starting_mode)",
            ),
            Concern.PROMPT: Ruling(
                _D.WITHHELD,
                "not a mirror concern on any backend: the prompt reaches every "
                "harness as ordinary prompt text in the [AGENT SYSTEM PROMPT] "
                "context block, which is backend-agnostic and already works. A "
                "named agent outside a Bot's session also gets its own prompt as "
                "the envelope's _meta.systemPrompt (acp/claude_spec_prompt.py), "
                "for a caller that streams a provider with no context block",
            ),
            Concern.RESOURCES: Ruling(
                _D.WITHHELD,
                RESOURCES_NO_READER,
            ),
            Concern.HOOKS: Ruling(
                _D.NO_CHANNEL,
                "the harness is handed no spec, so Crew's turn loop fires the "
                "spec's postToolUse, userPromptSubmit, agentSpawn and stop hooks "
                "(agent_sdk/spec_hooks.py, ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS); "
                "a Bash call is named execute_bash for their matchers. preToolUse is "
                "the gap: Claude Code approves some calls without a permission "
                "request, so a Crew-fired gating hook would be skipped on those, and "
                "a new session whose spec has one gets a notice. Crew's OWN hooks "
                "(hooks.py, fired on ACP tool events) are unaffected",
                channel="settings.local.json `hooks`, the file Crew already creates "
                "for this backend under create-or-decline",
            ),
            Concern.TOOLS_SETTINGS: Ruling(
                _D.NO_CHANNEL,
                "kiro-cli's per-tool settings have no field on claude-agent-acp's session/new. "
                "Two are applied on this channel anyway: the shell denyByDefault and write "
                "fallbackAction deny allowlists are stamped on this session's own permission "
                "requests (acp/spec_tools_allowlists.py), with permissions.ask rules so those "
                "calls reach the gate. The rest (deniedPaths, web_fetch.blocked and the other "
                "entries) is applied nowhere. Its subagent.availableAgents is also applied: "
                "Crew's spawn gate reads it from the parent's spec on every backend "
                "(subagent_parts/agent_policy.py). A new chat session whose spec sets anything "
                "else gets one notice naming what of it goes unapplied "
                "(dashboard/chat_turn/turn_spec_hooks.py)",
                channel=TOOLS_SETTINGS_GATE_CHANNEL,
            ),
        }

    def session_params(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        permission_surface_owned: bool = False,
        work_dir: object = None,
        **kwargs: object,
    ) -> dict[str, object]:
        """The wire face: the ``mcpServers`` array for this session.

        ``stub_server_names`` are the pooled broker stubs the caller appends
        separately, and they must be excluded here rather than translated: a stub
        wraps — and is keyed by — the same name as the agent-spec entry it rewrites,
        so translating both halves would put two elements with one ``name`` into a
        single array. Either the raw entry shadows the stub and the session bypasses
        the broker, or both register and every pooled backend runs twice.

        **``permission_surface_owned`` is a precondition, not an option, and it
        defaults to withholding.** Crew's gate fires on
        ``session/request_permission``; a tool pre-approved in ``permissions.allow``
        never sends one, so Crew sees the ``tool_call`` notification only after the
        fact and cannot withhold it. The seed Crew authors carries
        ``defaultMode`` plus the spec's ``permissions.deny``, which is what puts a
        session under the gate — but the writer is create-or-decline, so a project
        that already has its own ``settings.local.json`` gets no seed. Handing a
        session the array while that file still loads would deliver
        ``spawn_run``, ``cron_add``, ``send_message`` and every configured server
        into a permission surface Crew does not control.

        So the array is withheld unless Crew governs the file -- authored it
        this session, verified byte-for-byte that it is a sibling Crew
        session's live seed identical to what this session would have written,
        or left a project-owned file out of the session's setting sources and
        carried its own settings inline (the caller's
        ``_permission_surface_governed``). The cost is
        stated rather than hidden: a session where neither holds runs with no
        Crew MCP tools, which is exactly how every claude session behaved before
        this array existed, so nothing regresses — it simply does not gain tools
        Crew could not take back.

        ``work_dir`` is the session's project checkout, and it is required for
        CORRECTNESS rather than convenience: kiro-cli resolves ``--agent`` against
        ``<work_dir>/.kiro/agents`` as well as the user level, so omitting it makes a
        project-only agent read as "no spec" and drops the ``tools`` allowlist that
        spec declared. A mirror cannot discover the checkout on its own, so the
        caller passes it.

        Blocking — it reads the agent spec. The caller warms this on the spawn path
        and serves the shared ``session/new`` call site from that cache (H13). The
        client calls :meth:`session_projection`; this method IS that projection's
        ``params``, so the two faces cannot drift.
        """
        stubs = kwargs.get("stub_elements") or ()
        return self.session_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stubs if isinstance(stubs, (list, tuple)) else (),
            permission_surface_owned=permission_surface_owned,
            work_dir=work_dir,
        ).params

    def session_projection(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        stub_elements: Collection[Mapping[str, Any]] = (),
        permission_surface_owned: bool = False,
        work_dir: object = None,
        **kwargs: object,
    ) -> SessionProjection:
        """The structured face: translation AND pooled stubs, one rule over both.

        The shared gateway's broker stubs are placed HERE rather than by the
        client's shared append, for the reason codex already placed its own: the
        two withhold rules this mirror applies must cover BOTH halves of the
        array, and an append the mirror never sees bypasses them.

        * **The permission-surface precondition covers the stubs.** A stub is a
          working server (``spawn_run``, ``cron_add``, every pooled backend), so
          appending it after :meth:`session_params` withheld the translated half
          would hand an ungoverned permission surface exactly the tools the
          withhold exists to keep off it.
        * **The spec's ``tools`` allowlist covers the stubs.** The gateway
          overlay is written per agent from the GLOBAL settings file as well as
          the agent's own spec, so it can carry a stub for a server this agent's
          ``tools`` never references -- and a stub is that server, under the same
          name. The translated half was filtered by that allowlist; the stubs
          are held to the same one, from the same parse, or the unreferenced
          server mounts anyway the moment the gateway pools it.

        A stub for a server the spec narrows per tool stays MOUNTED here, unlike
        codex: the narrowing rides ``permissions.deny`` in ``settings.local.json``
        (``mcp__<server>__<tool>``), which matches the stub because the stub
        registers under the same server name. Withholding it would drop a server
        this backend can narrow correctly.

        ``denied_tools`` stays empty: the deny channel is the settings file, not
        a client-side refusal. ``kwargs`` may carry ``session_key`` /
        ``channel_id``; only the key is read, and only to find a crewmate's worker
        spec -- a claude MCP child inherits the adapter's process env, so identity
        needs no element-level carry. ``session_control_mounted``, when the client
        hands it, is what this start mounts, which a worker's conducting kit follows.

        Same blocking allowance and the same wiring obligation as
        :meth:`session_params` (H13).
        """
        mounted = kwargs.get("session_control_mounted")
        projection = session_mcp_projection(
            agent,
            stub_server_names=stub_server_names,
            work_dir=work_dir,  # type: ignore[arg-type]
            # A crewmate's worker reads its own spec by its session's record, and its
            # MCP tool limits ride the seed's deny rules
            # (``session_mcp_crewmate.crewmate_worker_deny_rules``).
            session_key=str(kwargs.get("session_key") or ""),
            worker_mcp_tool_limits_honoured=self.backend
            in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
            worker_native_tool_limits_honoured=self.backend
            in ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
            default_crew_servers=self.backend in ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
            session_control_mounted=mounted if isinstance(mounted, bool) else None,
            bot_app_tools_carried=self.backend in ACP_BACKENDS_MATE_WORKER_KIT,
            # A Side Chat session starts with the read built-ins and no server, so a
            # side turn on a worker chat may take its parent's Bot.
            side_turn_confined=kwargs.get("side_read_only") is True,
        )
        builtin_tools = _session_builtin_tools(
            agent, projection.agent_spec, str(kwargs.get("session_key") or "")
        )
        out: list[dict[str, Any]] = list(projection.servers)
        for stub in stub_elements:
            if not isinstance(stub, Mapping):
                continue
            name = stub.get("name")
            if not projection.allowlist.grants(str(name)):
                # WARNING, not info: this is the one diagnostic for a pooled
                # server an existing claude session stops receiving, and the
                # default log level would swallow an info line.
                logger.warning(
                    "session MCP: not mounting pooled stub %r -- the agent spec's `tools` "
                    "does not reference it, and the allowlist that filtered the translated "
                    "half applies to a stub of the same name",
                    name,
                )
                continue
            out.append(dict(stub))
        if not permission_surface_owned:
            logger.warning(
                "session MCP: withholding the whole mcpServers array, pooled broker stubs "
                "included -- Crew does not govern this session's .claude/settings.local.json, "
                "and a tool approved in a file Crew does not govern would never reach Crew's "
                "permission check. This session runs without Crew's MCP tools. The ACP "
                "client's log lines for that file name the cause and its fix; removing the "
                "file does not help while another Crew session holds it.",
            )
            # Each server the array would have carried is named for the session's
            # report; one the build already left out keeps its own reason.
            held = dict(projection.withheld)
            for element in out:
                if isinstance(element.get("name"), str):
                    held.setdefault(element["name"], WITHHELD_SETTINGS_UNGOVERNED)
            return SessionProjection(
                params={"mcpServers": []},
                zero_tools=projection.zero_tools,
                builtin_tools=builtin_tools,
                withheld_servers=tuple(held.items()),
            )
        return SessionProjection(
            params={"mcpServers": out},
            # Nothing is withheld here for a per-tool narrowing -- this backend
            # re-expresses that as ``permissions.deny`` rules and keeps the server
            # mounted -- but a whole-server disable has no such form, so the one
            # caller that appends an element of its own must still see it.
            disabled_servers=projection.disabled_servers,
            derived_spec_snapshot=projection.derived_spec_snapshot,
            zero_tools=projection.zero_tools,
            agent_spec=projection.agent_spec,
            builtin_tools=builtin_tools,
            withheld_servers=projection.withheld,
        )


def _session_builtin_tools(
    agent: str | None, spec: object, session_key: str
) -> tuple[str, ...] | None:
    """The claude built-ins *agent*'s session keeps (``SessionProjection.builtin_tools``).

    A Bot's worker keeps the built-ins of the native tools its file does not
    exclude. A named agent whose spec Crew does not write keeps the built-ins of
    the tools its spec ``tools`` lists (``claude_agent_builtin_tools``). Either
    rides the session's ``tools`` option, which no settings file can widen, so it
    holds on a withheld array too. ``None`` for every other session, which keeps
    claude's whole preset (``tools: []`` has its own zero-tool path).
    """
    from kiro_crew.agent_sdk.spec_builtin_tools import _crew_written_agents
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.members import is_crewmate_worker_session

    if not agent or not isinstance(spec, dict):
        return None
    if agent == MATE_WORKER_AGENT:
        # Keyed on the agent, as the read that let those excludes through is.
        excluded = spec.get("excludedTools")
        if not isinstance(excluded, list):
            return None
        return claude_worker_builtin_tools(ref for ref in excluded if isinstance(ref, str))
    if agent in _crew_written_agents() or is_crewmate_worker_session(session_key):
        return None
    return claude_agent_builtin_tools(spec.get("tools"))


def side_session_builtin_tools(
    agent: str | None, session_key: str, work_dir: str | None
) -> tuple[str, ...] | None:
    """The built-ins a Bot worker's claude Side Chat on *session_key* starts with.

    Read from the projection that session's start reads (a confined side turn on
    this mirror), so a limit the Bot gains while its Side Chat is open changes the
    answer, and a limit the start would refuse refuses here the same way. ``None``
    for any agent but the worker, or a worker that excludes no built-in. Blocking.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if agent != MATE_WORKER_AGENT:
        return None
    return (
        ClaudeCodeMirror()
        .session_projection(
            agent,
            permission_surface_owned=True,
            work_dir=work_dir,
            session_key=session_key,
            side_read_only=True,
        )
        .builtin_tools
    )
