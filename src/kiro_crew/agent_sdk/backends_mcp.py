"""Where a harness gets its MCP servers and agent specs, and how its tool surface is
shaped.

Whether the server list travels as a per-session array or in an agent file, which
spec forms and levels a host reads, how the broker-overlay lookup is scoped, and the
tool-surface memberships beside them: a total ``tools: []`` ban, pruning an
unstartable stdio element, the Tool Search settings channels and config hot reload.

One of the owners of the harness vocabulary in :mod:`kiro_crew.agent_sdk.backends`,
which re-exports every name defined here and is the import path callers use. Like that
module it is a leaf: nothing here imports ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.platform`` at module scope. ``scripts/check_harness_parity.py`` lists this file
in ``VOCABULARY_PATHS``, which is what lets its ``ACP_BACKEND*`` names be defined here.
"""

from __future__ import annotations

from typing import Any, FrozenSet

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)

# ── Capability: where a harness gets its MCP servers ──

#: Harnesses that receive their MCP servers as a PER-SESSION array on
#: ``session/new`` / ``session/load`` instead of reading an agent file.
#:
#: kiro-cli (and KAS, which is kiro-cli's relay) is handed ``--agent`` and loads
#: the spec itself, so Crew passes it an empty array — a duplicate there would
#: shadow the spec's own entries. claude-agent-acp reads no agent file at all, so
#: the array is the only channel CREW has onto the session's MCP surface (the harness
#: mounts what its own user- and project-scope ``mcpServers`` and plugins declare
#: beside it): an empty one means the harness works while every Crew tool is
#: silently absent. The round trip is recorded live on claude-agent-acp 0.115.0
#: (``test/fixtures/acp_frames/claude/mcp-stdio-mount-live.jsonl``): one element
#: shaped by ``_acp_server_entry`` mounted, and its tool ran as
#: ``mcp__crew-probe__crew_probe_echo`` (titled ``crew-probe: crew_probe_echo``)
#: after a ``session/request_permission``.
#:
#: codex-acp is the second member, and it joins on the same terms rather than on
#: an exact likeness to claude: it does load a config file of its OWN
#: (``~/.codex/config.toml``, which Crew never writes — create-or-decline), and its
#: ``build_session_config`` merges the client's array on top of what that file
#: declared. What makes it a member is the part that matters here: it reads no
#: ``~/.kiro/agents/<name>.json``, so this array is the only channel CREW has, and
#: an empty one means Crew's own control plane never reaches the session.
#:
#: A membership set rather than ``_is_claude`` because this is a property of the
#: transport, not of Anthropic: any ACP adapter that does not read Crew's agent
#: spec belongs here, and the next such harness should join the set rather than
#: add a second branch at the call site (harness-parity H6).
#
# opencode is the third member. Its ``initialize`` result --
# ``mcpCapabilities: {"http": true, "sse": true}`` -- does not mean "no stdio": ACP's
# ``McpCapabilities`` schema has exactly two boolean fields, ``http`` and ``sse``, and
# NO stdio field, so a conforming agent cannot advertise stdio at all and that answer
# is what full support looks like. Measured on opencode 1.18.30, the element
# ``acp.session_mcp.acp_server_element`` emits is accepted, the named child is
# spawned, its tools are listed and the element's ``env`` reaches it. The shared
# gateway's broker stubs are stdio elements too
# (``mcp_gateway.session_servers._acp_server_entry``), and ``_pooled_mcp_servers``
# appends them to this array for opencode when pooling is on. See
# ``providers/mirrors/opencode.py``.
#
# Pi is a member, and it is the one member whose array is NOT what mounts the
# servers. ``pi-acp`` accepts the array on ``session/new``, stores it on its session
# state, and never hands it to the ``pi`` process (its own documentation lists MCP
# under its limitations, and an array-only drive spawns no server). What mounts
# them is Crew's gate extension: the launch writes the SAME composition to an
# owner-only handoff file bound to the session nonce and sealed with a key only that
# spawn's environment carries (``acp.harness.pi.pi_mcp_handoff_payload``), and the extension registers each
# entry with pi's built-in MCP support (``pi.registerMcpServer``; the release that
# carries it is ``PI_MIN_VERSION``). The array still travels on the wire because
# the session report reads its roster from it. Captured as a ROUND TRIP against
# pi-acp 0.0.36 over pi 1.11.0: ``test/fixtures/acp_frames/pi/mcp-stdio-mount-live.jsonl``
# -- the server is asked ``initialize``, ``tools/list`` and ``tools/call``, the call
# raises ``session/request_permission`` through the gate first, and the tool's own
# result reaches the turn. A same-named server in pi's own ``mcp.json`` (user-level,
# or a trusted project's) outranks an extension's registration, so the extension
# refuses that name's tools.
# goose is the fourth member and it joins on a ROUND TRIP rather than on an accepted
# element, which is the distinction pi's exclusion exists to draw. Measured on
# goose 1.64.0: one element shaped as ``acp.session_mcp.acp_server_element`` emits is
# placed on ``session/new``, and goose asks the named stdio child ``initialize``,
# ``notifications/initialized``, ``tools/list`` and ``tools/call``, with the tool's
# own result arriving back on ``tool_call_update``. Its ``initialize`` advertises
# ``mcpCapabilities: {"http": true, "sse": false}`` and no stdio flag, which is the
# same absence-of-an-impossible-field non-evidence recorded for opencode above.
# goose surfaces such a tool as ``<serverName>__<toolName>`` -- a double underscore
# and no ``mcp__`` prefix -- and carries ``toolName`` and ``extensionName``
# separately in ``_meta.goose.toolCall``.
#
# One hazard rides along, and it is the INVERSE of a session that fails whole: an
# element whose command cannot start does not fail ``session/new`` on goose. The
# session is created normally with that element dropped, so an unstartable pooled
# broker stub costs no session here but leaves a healthy-looking one carrying none of
# Crew's tools.
#
# deepseek IS a member, on a captured ROUND TRIP rather than on the advertisement or
# on a mount that was merely attempted:
# ``test/fixtures/acp_frames/deepseek/mcp-stdio-mount-live.jsonl``. Its ``initialize``
# result carries ``mcpCapabilities: {"http": true}``, which names only the transports
# ACP v1 treats as OPTIONAL -- stdio is the baseline every v1 agent may serve, so an
# absent stdio flag is not a refusal. In that capture ``session/new`` is sent one
# element shaped as ``mcp_gateway.session_servers._acp_server_entry`` emits a pooled
# broker stub, pointing at a real stdio MCP server; it returns a sessionId, the server
# is asked ``initialize``, ``tools/list`` AND ``tools/call``, and the turn carries a
# ``tool_call`` titled ``mcp__<serverName>__<toolName>`` with the server's own result.
# The premise is load-bearing, which is why it is captured and not declared: if stdio
# were refused, ``session/new`` would fail WHOLE rather than degrade, and the harness
# would be broken rather than tool-less -- see
# ``mcp-stdio-rollback-live.jsonl`` for what an unstartable element actually does.
# It reads no ``~/.kiro/agents/<name>.json``, so this array is the only channel Crew
# has to it.
#
# copilot is a member on pi's terms: the array is composed and sent like every
# member's, and for its STDIO half it is not what mounts the servers. Copilot CLI
# 1.0.100 rejects a stdio element on ``session/new`` -- its own log says "Rejecting
# non-http/sse MCP server ... from client", the wire says nothing, and the server
# is never started -- while it serves ``http`` and ``sse`` elements from there. Its
# stdio servers come from ``--additional-mcp-config`` at launch, so the copilot
# launch writes the stdio half of this same composition to an owner-only file and
# names it on the argv (``acp.harness.copilot``). Captured as a ROUND TRIP:
# ``test/fixtures/acp_frames/copilot/mcp-stdio-mount-live.jsonl`` -- the server is
# asked ``initialize``, ``tools/list`` and ``tools/call``, the call raises
# ``session/request_permission`` first, and the tool's own result reaches the turn.
# The array still carries the stdio elements on the wire because the session report
# and the mount check read their roster from it, and each transport has exactly one
# channel that mounts it, so nothing is mounted twice.
#
# strands is a member on pi's terms, one step further: the array is composed like
# every member's, and none of it goes on the wire. The Strands CLI refuses a
# non-empty ``session/new`` array in its Python-project mode, so the strands launch
# writes the whole composition to an owner-only ``--mcp-config`` file
# (``acp.harness.strands``) and the CLI mounts it at start, with its own discovery of
# other tools' MCP files switched off. Captured as a round trip:
# ``test/fixtures/acp_frames/strands/mcp-stdio-mount-live.jsonl``.
# mimocode is a member on a ROUND TRIP rather than on its ancestry: driven on 0.1.15,
# the element ``acp.session_mcp.acp_server_element`` emits was mounted, the server
# was asked ``initialize``, ``tools/list`` and ``tools/call``, and the call came back
# under opencode's fused title (``crew-probe_crew_probe_echo``) after a permission
# request (``test/fixtures/acp_frames/mimocode/mcp-stdio-mount-live.jsonl``).
ACP_BACKENDS_SESSION_MCP_ARRAY: FrozenSet[str] = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_PI,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_STRANDS,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Backends that load an agent defined as ONE markdown file (YAML frontmatter
# plus the body as the system prompt) -- the form the v3 engine and Kiro IDE
# read from ``~/.kiro/agents/<name>.md``. Kiro Crew's own discovery lists that
# form for every backend (``kiro_crew.agent_spec_format``), so a session can
# select an agent its HOST cannot load: kiro-cli discovers ``*.json`` only, so a
# markdown-only agent selected there is not the active mode after
# ``session/new`` and fails the runtime's existing activation guard, exactly as
# a missing JSON spec does. Nothing is refused BEFORE the spawn on account of
# this set (harness-parity H13); membership decides only how that guard
# explains the failure -- the markdown file and the members that can run it,
# rather than a JSON repair. Read through the harness
# (``reads_markdown_agent_specs``), never as "is KAS": a host added later that
# reads markdown joins here and gets no markdown explanation. KAS is
# a member because Crew reads the spec itself and hands it over the wire, so the
# on-disk form is Crew's to parse; codex-acp, opencode, pi, claude-agent-acp,
# goose and deepseek are not members because none of them reads
# ``~/.kiro/agents`` at all (``ACP_BACKENDS_SESSION_MCP_ARRAY``).
# KAS is captured live on KAS 0.66.58 (kiro-cli 2.33.1):
# ``test/fixtures/acp_frames/kas/markdown-agent-live.jsonl``. A markdown agent
# read with ``load_agent_spec`` and bound with ``customAgents`` plus
# ``session/set_mode`` got its body applied as the prompt and its ``tools``
# applied. KAS 0.66.43 (kiro-cli 2.32.0) dropped the prompt of every custom
# agent, JSON or markdown. Below kiro-cli 2.33.1 the relay route still runs, and a
# new chat gets an upgrade notice (``acp.harness.kas.kas_agent_prompt_issue``).
ACP_BACKENDS_MARKDOWN_AGENT_SPECS = frozenset({ACP_BACKEND_KAS})

# Backends whose agent's MCP SERVERS come from the USER-LEVEL spec alone, so a
# checkout's same-named spec never puts a server of its own in their session.
#
# Every other host takes the nearer layer's servers too: kiro-cli reads
# ``<project>/.kiro/agents/`` itself for ``--agent``, and a MIRRORED host receives
# the array ``acp/session_mcp.py`` translates, which is project-nearest-first. KAS
# resolves the agent nearest-first as well (``acp.harness.kas.resolve_projected_spec``),
# but a checkout's spec there never supplies a server: a project-only agent gets
# its prompt and visible tools and no servers, and a name the user level declares
# keeps the user-level spec, because a server is a command and a cloned repository
# is untrusted input.
#
# What membership decides is the SCOPE of the broker-overlay lookup
# (``mcp_gateway.session_servers``). That overlay is keyed by agent name and is
# also written from the user-level directory, so for every OTHER host a
# checkout-declared name means the overlay holds no stubs for this session. For a
# member the reverse holds: the user-level servers ARE the ones running, so scoping
# its lookup would suppress the stubs for servers the session really has and run
# them outside the pool, outside caller-identity attribution and outside broker
# governance. Read through the runtime's own scope helper, never as "is KAS": a
# host added later whose servers come from the user level alone joins here.
ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY = frozenset({ACP_BACKEND_KAS})

# Backends that never take an agent's grants (``allowedTools``, a server's
# ``autoApprove``) from the spec FILE: Crew projects the spec onto the wire at
# session start and filters both lists against the live governance ceiling there
# (``acp.kas_agents._ceiling_permitted``, ``kas_permissions.merge_user_permissions``).
# kiro-cli is the opposite: it reads the file for ``--agent`` and honours both lists
# before Crew's PreToolUse gate, so the only way Crew can hold the ceiling on it is to
# rewrite the file.
#
# Members are the hosts that take ``allowedTools`` and ``autoApprove`` from the
# ``~/.kiro/agents`` spec file itself. Crew never rewrites a crew-bound spec it does
# not own, so a start on a member is refused while that file's grants exceed the
# ceiling (``fork_refresh.require_shared_template_within_ceiling``). Every other host
# gets Crew's projection of the spec, which filters both lists (KAS) or forwards
# neither (the adapted harnesses), so its starts are never refused for them. A
# harness that reads the file's grants itself must join. Such a host also reads a
# checkout's spec for the agent with its ``mcpServers`` and ``hooks``, so a start on a
# member is refused on one that declares either (``acp.project_agent_commands``).
ACP_BACKENDS_SPEC_FILE_GRANTS = frozenset({ACP_BACKEND_KIRO})


def overlay_project_scope(backend: str, work_dir: Any) -> dict[str, Any]:
    """The overlay-lookup scope keywords for *backend*'s session.

    The ONE decider, so every call site that resolves the overlay -- ``AcpClient``
    and ``AcpRuntime`` alike -- answers from
    :data:`ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY` rather than from its own
    spelling. A host reading the user level alone joins the set and both paths
    change together; the alternative, one path keyed on the set and the other
    hardcoding the session's checkout, silently mis-scopes the next such host,
    which is the defect this function exists to make unreachable.

    Returned as keywords to SPLAT, because the checkout is not the whole scope:
    which spec FORMATS this session's agent resolution SEES is the other half. A
    project spec shadows the user-level overlay only in a form that resolution
    honours, and the two halves must name the same file.

    ``markdown_specs`` and ``dispatchable_only`` are two facets of ONE question --
    which resolver decides this session's agent spec -- so they are computed here
    together rather than derived from each other at a call site.

    A MIRRORED host's array is composed by Crew from a spec ``acp.session_mcp``
    resolves through ``_project_spec_path_for``: it scans both forms and matches on
    ``agent_discovery.project_agent_name``, which falls back to the filename stem.
    So the overlay lookup must match the same way -- both forms, no parse
    requirement. That is not a formality: when that resolver matches a project file
    it returns that file's read and does NOT fall back to the user level, so a
    MALFORMED project spec leaves the projection with no spec at all, no ``tools``
    allowlist and no project servers. Keeping the user-level stubs on top of that
    would put servers in the session that nothing in force declares.

    kiro-cli instead resolves ``--agent`` from the checkout ITSELF, discovers the
    JSON form there (measured on 2.22.0, and pinned by the
    ``KIROCREW_E2E_REAL_KIRO_CLI``-gated test), and reports a malformed spec as an
    error offering no such mode -- so it runs the user-level agent, whose stubs must
    therefore be kept. Hence JSON only, and a parse required.

    :data:`ACP_BACKENDS_MARKDOWN_AGENT_SPECS` -- a host reading the markdown form
    from a checkout itself -- is deliberately NOT OR-ed in: its only member also
    takes its servers from the user level alone and leaves above, so the term would have no caller
    able to reach it. ``test_agent_sdk_capabilities`` pins that containment, so a
    host which breaks it fails there naming this function.

    The import is deferred because the mirror registry imports THIS module at its
    own top level. It is not wrapped: an import that does not resolve is a
    packaging fault, and answering "kiro-shaped" for a mirrored host because of one
    would silently reinstate the stub-shadowing this scope exists to prevent.

    ``work_dir`` is passed through untouched (``str``, ``Path`` or ``None``) so
    the caller keeps whichever form it already holds.
    """
    if backend in ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY:
        return {}
    from kiro_crew.providers.mirrors.registry import has_mirror

    mirrored = has_mirror(backend)
    return {
        "work_dir": work_dir,
        "markdown_specs": mirrored,
        "dispatchable_only": not mirrored,
    }


# Backends whose agent spec's own ``mcpServers`` reach the session OFF the wire --
# by a channel other than the ``session/new`` ``mcpServers`` array.
#
# The unresolved-``@server``-ref detector (``agent_sdk.mcp_refs``) judges a spec's
# ``tools`` refs against the servers Crew's projection delivers, and for an
# array-backed host that is the wire array: what is not in it, Crew did not mount
# (the harness may still mount a same-named server from a configuration of its
# own, which the detector never reads -- so its line says "may", never "absent").
# These two hosts mount the spec's servers by another channel, so for them the
# spec's own server names are satisfied by construction and only a ref naming a
# server the spec does NOT declare is unresolved. kiro-cli resolves ``--agent``
# itself and loads the spec's servers from disk, which is why Crew hands it an
# empty array. KAS receives the spec's servers as a projected agent definition in
# ``_meta.kiro.customAgents`` (``acp/kas_agents.py``), with only the broker stubs
# on the array. codex is NOT a member: the array Crew sends is the whole of what
# it mounts, so judging its refs against that array is exactly right. Read by
# membership rather than as "is kiro": a host added later that mounts a spec's
# servers by its own channel joins here, and the detector says nothing wrong about
# it on day one.
# Both members are captured live with an EMPTY session/new mcpServers array and the
# spec's own server still reached: kiro-cli 2.35.1 ``--agent probe`` off disk,
# ``test/fixtures/acp_frames/kiro/spec-servers-off-wire-live.jsonl``; KAS 0.66.70
# via ``_meta.kiro.customAgents``, ``test/fixtures/acp_frames/kas/client-meta-settings-live.jsonl``
# (same run: the projected probe server's tool ran off the empty array). In each
# the model called ``@probe/probe_codeword`` and it returned ``tangerine-42``.
ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KAS})

#: Backends whose harness runs some of its own tools without a permission request
#: even under the asking posture Crew seeds and reads back. A refusal Crew applies at
#: the permission request therefore never meets those calls: the zero-tool ban's
#: ``AcpClient._deny_zero_tools`` among them, which is why membership here keeps a
#: backend out of ``ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`` whatever its routing.
#:
#: mimocode: ``memory``, ``history`` and ``task`` never consult its permission service
#: (``tool/memory.ts``, ``tool/history.ts``, ``tool/task.ts`` hold no ``ctx.ask``). Its
#: ``mimo debug agent build`` lists all three on the xiaomi model, and no switch
#: removes them.
#:
#: antigravity: under the ``default`` mode Crew writes, 1.4.4 runs its file reads
#: without a permission request
#: (``test/fixtures/acp_frames/antigravity/turn-live-tools.jsonl``), and no mode
#: makes them ask.
ACP_BACKENDS_UNASKED_NATIVE_TOOLS = frozenset({ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_MIMOCODE})


# Backends on which an agent spec's ``"tools": []`` is honoured as a total ban --
# no MCP server AND no harness-native tool (Bash, file edit, ...) is callable --
# rather than merely an MCP-server allowlist that leaves native tools reachable.
#
# Membership is the join of three facts, not a name pattern:
#
# * ``Routing.AGENT_SPEC`` (kiro, kas) -- the harness itself reads the spec and
#   refuses every tool NATIVELY, so nothing else is needed. Measured on kiro-cli
#   2.34.0 (``test/fixtures/acp_frames/kiro/zero-tools-live.jsonl``, the saved
#   spec read through ``--agent``) and KAS 0.66.62
#   (``test/fixtures/acp_frames/kas/zero-tools-live.jsonl``, the spec sent as
#   ``customAgents`` and bound with ``session/set_mode``): asked for a shell
#   command, a file write, a file read and the tool of an MCP server the spec
#   declares, with every permission request answered allow, neither raised a
#   ``tool_call`` or a permission request and nothing reached the disk.
# * a routing in ``tool_gate.ENFORCED_ROUTINGS`` whose non-ROUTED verdict actually
#   refuses a session, AND something that computes ``zero_tools`` from the spec
#   parse (``acp/session_mcp.py``'s ``SessionMcpProjection.zero_tools``) -- a mirror
#   in ``providers/mirrors/registry.py``'s ``MIRRORS``, or, for a mirror-less host
#   whose declared projection is ``ProjectionKind.BROKER_ONLY`` (pi),
#   ``AcpClient._mirrorless_member_mounts`` reading the same parse -- AND the
#   session is served by ``AcpClient`` rather than ``AcpRuntime``. The runtime's
#   own refusal, ``AcpSessionHandle._deny_zero_tools``, serves only codex, and
#   codex runs some calls without asking, so that ban stays partial (see the
#   codex paragraph below).
#
# Today that is opencode and goose (``Routing.VERIFIED_SEEDED_SETTINGS``) and
# deepseek (``Routing.VERIFIED_GATE_EXTENSION``): mirrored, not in
# ``ACP_BACKENDS_ACP_RUNTIME``. deepseek's mirror reads ``zero_tools`` from
# the shared session MCP projection. opencode is measured end to end through
# ``AcpClient`` on opencode 1.19.6, the lane's pin:
# ``test/fixtures/acp_frames/opencode/zero-tools-refused-live.jsonl``. opencode
# still offered its native tools, and the ``bash``, ``write`` and ``read`` calls each
# raised ``session/request_permission``, which ``_deny_zero_tools`` refused before
# any consumer saw it; nothing reached the disk.
#
# pi (``Routing.VERIFIED_GATE_EXTENSION``) is the mirror-less member. pi runs every
# tool call without asking, and Crew's gate extension
# (``agent_sdk/gate_extensions/pi/``) turns each one -- built-in, MCP or any other --
# into a confirm dialog pi-acp forwards as ``session/request_permission``; the call
# runs only on an approving answer. So the refusal needs nothing pi-shaped: the
# spec's ``tools`` is read beside the member mounts and ``_deny_zero_tools`` answers
# every request with the reject option. Measured end to end on a zero-tool spec:
# ``test/fixtures/acp_frames/pi/zero-tools-refused-live.jsonl`` (pi-acp 0.0.36 over
# pi 1.11.0, driven through ``AcpClient``) holds a ``write``, a ``bash``, an MCP call
# and a tool pi does not have, each ended ``failed`` with nothing on disk, and a
# session with no gate extension is refused before its first prompt by the routing.
#
# claude is a member on a ground of its own: a zero-tool session MOUNTS NO TOOL, so
# no call is made for a refusal to judge. Its routing, ``Routing.SEEDED_SETTINGS``,
# is still not enforced by this core (see ``Routing``'s docstring and
# ``tool_gate.ENFORCED_ROUTINGS``), and an operator's own ``~/.claude`` settings can
# pre-approve a tool, skipping ``session/request_permission``. So the ban is not
# left to ``_deny_zero_tools``: ``AcpClient._claude_session_meta`` sends
# ``_meta.claudeCode.options.tools`` empty (no built-in exists) with
# ``strictMcpConfig`` (no user, project or plugin server), the wire array must be
# empty (``refuse_claude_zero_tool_mounts``), and an adapter below
# ``CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`` is stopped before its first prompt.
# Membership also binds ``_deny_zero_tools``, for any request that still arrives.
# Measured on claude-agent-acp 0.115.0, the installers' pin:
# ``test/fixtures/acp_frames/claude/zero-tools-refused-live.jsonl``. With a project
# allow rule for Bash, Write and WebFetch in force, a prompt asking for all three
# raised no ``tool_call`` and no permission request and nothing reached the disk;
# the same session without the options ran Bash and Write unasked.
#
# codex is NOT a member: its sessions are served by ``AcpRuntime`` /
# ``AcpSessionHandle`` (``acp/runtime_class.py``, ``acp/session_handle_class.py``). The
# runtime copies the mirror's ``zero_tools`` onto the handle as ``spec_zero_tools`` on
# ``session/new`` and ``session/load``, and ``AcpSessionHandle._deny_zero_tools`` then
# refuses every ``session/request_permission`` (a command, a file change, an MCP call, a
# native child's request) before any consumer sees it. That ban is partial: in
# ``mode=read-only`` codex-acp 2.3.0 asks nothing before a passive read, a hosted web
# search or a command its sandbox allows, and codex runs a tool from an MCP server in the operator's own
# ``config.toml`` that it approves itself, so those calls run and a total ban cannot be
# honoured. A new session
# says so in a notice (``AcpSessionHandle.zero_tool_ban_notice``).
#
# copilot is NOT a member although it is mirrored, ``AcpClient``-served and its
# ``Routing.SESSION_CONFIG`` is enforced: Copilot CLI 1.0.100 reads a file inside the
# session's own directory WITHOUT a permission request (measured -- its ``view``
# ran unasked), so ``_deny_zero_tools`` never sees that call and a total ban cannot
# be honoured.
#
# strands is a member on pi's grounds: Crew's gate module raises an interrupt for
# EVERY tool call of every Strands ``Agent`` in the process -- built-in, the
# project's own, vended or MCP -- which the CLI forwards as
# ``session/request_permission``, so ``_deny_zero_tools`` sees each one; it is
# mirrored, enforced (``Routing.VERIFIED_GATE_EXTENSION``) and ``AcpClient``-served.
#
# A fourth fact excludes a backend that meets the other three: membership in
# ``ACP_BACKENDS_UNASKED_NATIVE_TOOLS``, a harness some of whose own tools run with
# no permission request at all. ``_deny_zero_tools`` runs at that request, so those
# calls stay live under ``"tools": []``. mimocode is excluded on this ground: it is
# mirrored, enforced and served by ``AcpClient``, but its ``memory``, ``history``
# and ``task`` tools never ask.
#
# antigravity is NOT a member although its routing is enforced and it is
# ``AcpClient``-served: on a signed-in 1.4.4 turn its file reads completed without
# reaching ``session/request_permission``
# (``test/fixtures/acp_frames/antigravity/turn-live-tools.jsonl``), so a refusal at
# the permission request never meets them: the fourth fact, as a member of
# ``ACP_BACKENDS_UNASKED_NATIVE_TOOLS``. The knowledge/research pool therefore
# does not select it as a zero-tool-safe worker.
ACP_BACKENDS_HONOR_ZERO_TOOL_BAN = (
    frozenset(
        {
            ACP_BACKEND_KIRO,
            ACP_BACKEND_KAS,
            ACP_BACKEND_CLAUDE,
            ACP_BACKEND_OPENCODE,
            ACP_BACKEND_GOOSE,
            ACP_BACKEND_DEEPSEEK,
            ACP_BACKEND_PI,
            ACP_BACKEND_STRANDS,
        }
    )
    # The fourth fact, applied rather than restated: a backend whose own tools run
    # unasked cannot honour the ban, whatever the literal above says about it.
    - ACP_BACKENDS_UNASKED_NATIVE_TOOLS
)

# Backends that honour a remote MCP entry's ``oauth`` block (the pre-registered
# client id, redirect URI and scopes a Connections provider writes). Only kiro-cli
# reads it: it loads the entry from the agent file it was launched with. KAS takes
# its agents over ``_meta.kiro.customAgents``; from engine 0.66.104 that schema keeps
# a public client's ``clientId`` and ``redirectUri`` (``kas_engine_features.carry_oauth``).
# A confidential client's block, one naming ``clientSecret``, reaches only an engine
# that announced ``mcpOAuthClientSecret`` (0.66.135, and only when Crew declared
# ``secretStorage``, i.e. ``agent.kas_persist_mcp_sign_in``): Crew sends the block
# without the secret and the secret through ``_kiro/mcp/oauth/setClientSecret``
# (``kas_client_secret``). Every pre-registered Connections provider is
# confidential, and this set is read where no engine is running yet (the
# Connections page): which engine a KAS chat gets, and whether it announces the
# flag, is known only once it starts. So KAS stays out, and the page keeps marking
# those providers kiro-cli only rather than offer a sign-in an older engine cannot
# finish. A backend joins only once every engine its path runs carries the block.
ACP_BACKENDS_REMOTE_MCP_OAUTH = frozenset({ACP_BACKEND_KIRO})

# Backends whose sessions reach a Crew-owned Connection (``crew_oauth`` preview)
# through the gateway bridge instead of the vendor's own sign-in. A member must
# raise a permission request for every bridged call that names the server with a
# trusted identity and the tool's arguments as the MCP server receives them, since
# the gateway proxy forwards a ``tools/call`` only against the approval minted from
# that request. KAS (forced ``ask`` rule, ``_meta.kiro`` identity) and claude (placed
# server adopted from ``_meta.claudeCode``, ``rawInput`` is the tool input) meet that.
# The bridge's stdio child reads its snapshot from ``crew-oauth-bridge``, the one
# snapshot leaf an enforced harness's child may read (``kas-mcp-launch`` stays
# withheld). kiro-cli never joins: it runs the vendor's OAuth itself.
# goose names the server in ``_meta.goose.toolCall`` and its ``rawInput`` is the
# ``arguments`` it sends (``confirmation_request`` and ``McpClient::call_tool``).
# dsh names the tool only by the name it registers and dispatches by, the
# ``tool_call`` title, split for a bridged server alone
# (``permission_requests.bridged_title_identity``); its ``rawInput`` is the args
# object its MCP client sends. opencode stays out: its ask carries ``rawInput`` ``{}``
# and the arguments arrive only after the answer
# (``acp_frames/opencode/crew-oauth-bridge-args-live.jsonl``), so no approval binds them.
# Its remote servers stay loaded; one that asks for a sign-in is named by Crew's own
# credential-free probe (``acp/mcp_sign_in_probe.py``).
# Captured live: kas ``acp_frames/kas/mcp-live-apply-live.jsonl`` (``_meta.kiro.mcpTool``
# on the request), claude ``acp_frames/claude/mcp-stdio-mount-live.jsonl`` (the placed
# server on ``_meta.claudeCode.mcpServer``), goose
# ``acp_frames/goose/crew-oauth-bridge-args-live.jsonl``, deepseek
# ``acp_frames/deepseek/crew-oauth-bridge-args-live.jsonl``; the claude, goose and
# deepseek frames are replayed into an approval by
# ``test/test_crew_oauth_bridge_harnesses.py``.
# codex: ``rawInput`` is ``{server, tool, arguments}`` and ``arguments`` is what the
# server's ``tools/call`` carried, ``acp_frames/codex/crew-oauth-bridge-args-live.jsonl``;
# a tool marked ``readOnlyHint`` runs unasked, so the proxy strips ``annotations``.
# copilot: the bridge's stdio element rides the launch file, as the probe server of
# ``acp_frames/copilot/mcp-stdio-mount-live.jsonl`` did, and allow-always is answered once.
# pi: the gate envelope's ``input`` is the call's arguments,
# ``acp_frames/pi/mcp-stdio-mount-live.jsonl``; a Crew-owned Connection is the one spec
# server its broker-only composition carries (RFC row 3f). The server and tool come
# from the envelope's ``mcp`` owner, which the extension reads off its own registration
# table and Crew trusts for the Connection approval only.
# strands: the gate module's ``owner: mcp:<server>`` names the server and ``input`` the
# arguments, ``acp_frames/strands/mcp-stdio-mount-live.jsonl``.
ACP_BACKENDS_CREW_OAUTH_BRIDGE = frozenset(
    {
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_PI,
        ACP_BACKEND_STRANDS,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
    }
)

# Backends whose ``session/new`` array Crew prunes of stdio elements whose command
# certainly cannot be found (``acp.mcp_startable``), recording each one as a failed
# server on the session's MCP report. Membership is a MEASURED bad outcome without it:
# goose drops such an element silently and starts a session missing that server's
# tools (``test/fixtures/acp_frames/goose/mcp-stdio-dropped-live.jsonl``), and
# deepseek fails the whole ``session/new`` over it
# (``test/fixtures/acp_frames/deepseek/mcp-stdio-rollback-live.jsonl``). Both run on
# ``AcpClient``, which is where the prune is applied. copilot drops such a server the
# way goose does -- measured on Copilot CLI 1.0.100: a launch config naming a command
# that does not exist starts the session, logs "MCP server connection failed ...
# failed to spawn MCP server process" and nothing reaches the wire -- so its launch
# file is built from the pruned elements and the wire array is pruned the same way,
# which is what names the server on the session's MCP report. antigravity drops it
# the same way -- measured on Antigravity ACP 1.4.4 on Linux with an invalid API key:
# a ``session/new`` whose array names a command that does not exist still creates
# the session, and neither the wire nor the server's stderr names the server.
# mimocode drops such an
# element the way goose does, measured on 0.1.15: a session/new naming one stdio
# element whose command does not exist beside one that does starts the session, the
# working server's tool is called, and nothing on the wire names the missing one
# (``test/fixtures/acp_frames/mimocode/mcp-stdio-dropped-live.jsonl``).
ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP = frozenset(
    {
        ACP_BACKEND_ANTIGRAVITY,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_MIMOCODE,
    }
)

# Backends that have no client for the older HTTP+SSE transport, so Crew's relay
# (``acp.mcp_relay_launch``) stands between them and a server that speaks only that.
# MEASURED on each with one such server beside a streamable HTTP one, whose tools
# worked: codex and pi start the session without the server and name it nowhere, and
# goose and deepseek refuse a ``session/new`` that types an element ``sse``. claude,
# opencode and mimocode find the transport themselves; kiro-cli and KAS read their
# servers from their own files.
ACP_BACKENDS_MCP_SSE_RELAY = frozenset(
    {ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE, ACP_BACKEND_DEEPSEEK, ACP_BACKEND_PI}
)

# Backends that connect to such a server only when its element is typed ``sse``: MEASURED
# on copilot and strands, which leave an untyped one out of the session without a word
# and list and call its tools once it is typed. An MCP entry seldom says which transport
# its address speaks, so Crew types the element (``acp.mcp_relay_launch``).
ACP_BACKENDS_MCP_SSE_BY_TYPE = frozenset({ACP_BACKEND_COPILOT, ACP_BACKEND_STRANDS})

# Backends that refuse the whole ``session/new`` when one server of its array does not
# come up, so the user gets no chat at all for one broken server. MEASURED on deepseek
# with a server that answers 500, one that answers 401, a refused connection, a process
# that exits at once, one that never answers and one whose file does not exist: each
# time the start failed, and the working server beside it was lost with it. Crew's relay
# starts every server of such a session (``acp.mcp_relay_launch``) and answers in the
# place of one that did not come up, with no tools.
ACP_BACKENDS_MCP_FAILURE_ENDS_START = frozenset({ACP_BACKEND_DEEPSEEK})

# Backends that start the session but end every turn while one server of its array does
# not load. MEASURED on antigravity 1.4.4 and 1.5.2 (macOS arm64) with a remote
# server that answers 401 and with a local process that exits at once: ``session/new``
# succeeds, and each prompt answers "The MCP server '<name>' failed to initialize: ..."
# and ``end_turn``. Crew's relay stands in only for a server whose last status check
# failed: a remote one Crew's check reads as needing a sign-in may be signed in on the
# harness's own side, which a relay would hide (``acp.mcp_relay_launch``). A turn that
# still ends on one is failed by name (``acp.antigravity_mcp_failure``).
ACP_BACKENDS_MCP_FAILURE_ENDS_TURN = frozenset({ACP_BACKEND_ANTIGRAVITY})

# Backends that start a chat past a server that fails, but wait for one that never
# answers for longer than a user waits. MEASURED with a process that reads its input and
# says nothing: goose and copilot had not started after 150 s, and strands ended its
# process with "Python agent loading timed out". claude, codex, opencode and pi give such
# a server up within 45 s and go on. Crew's relay answers in its place, for a server
# whose last status check failed and for a local one with no check yet
# (``acp.mcp_relay_launch``).
ACP_BACKENDS_MCP_SILENCE_HOLDS_START = frozenset(
    {ACP_BACKEND_GOOSE, ACP_BACKEND_COPILOT, ACP_BACKEND_STRANDS}
)

# Backends that send no MCP init frame over ACP: no server-initialized, init-failure
# or sign-in notification follows ``session/new``. claude-agent-acp is one: Claude
# Code connects the session's servers inside its own process and waits for them in
# the first prompt, and a server that needs sign-in is offered as a URL elicitation,
# a request the turn reader answers. So the drain after ``session/new`` has nothing
# to wait for on these backends: it folds what was buffered while the start's own
# requests were answered and ends, instead of idling ``_DRAIN_IDLE_EXIT`` (0.5 s) on
# a quiet pipe before every new chat's first prompt. A frame that arrives later is
# not lost: the idle reader holds it and the first turn's reader reads it.
ACP_BACKENDS_NO_MCP_INIT_FRAMES = frozenset({ACP_BACKEND_CLAUDE})

# Backends that read reasoning effort from the workspace ``cli.json`` overlay
# (``chat.modelDefaults.<model>.<key>.effort``) at spawn. Only kiro-cli's Rust engine
# does. The file's scope is the WORK DIRECTORY, so every session in one project
# shares one entry per model: on kiro-cli that sharing is the engine's own, and Crew
# reads the file back at construction so its map names the level the engine will
# run. KAS never opens it -- its level travels as the ``effortLevel`` config option
# -- so reading it back there would run a new chat at whatever level another chat in
# the same work dir picked last. A non-member's level comes from the provider factory
# (the slot's own pick, persisted per slot, else the crew, role or global default),
# and the file is neither written, read back, nor cleared for it.
ACP_BACKENDS_EFFORT_OVERLAY = frozenset({ACP_BACKEND_KIRO})

# Backends that read the MCP Tool Search setting from the workspace ``cli.json``
# overlay (``toolSearch.*`` keys). Only kiro-cli's Rust engine does. KAS is in
# ``ACP_BACKENDS_KIRO_FAMILY`` but never opens that file: on the relay path
# nothing forwards it, so a Tool Search value written there for a KAS session is
# dead -- the setting looks on in the dashboard while the engine runs with it off.
# KAS takes the setting from the handshake instead (the set below).
ACP_BACKENDS_TOOL_SEARCH_OVERLAY = frozenset({ACP_BACKEND_KIRO})

# Backends that take feature settings from the ACP ``initialize`` request, under
# ``clientCapabilities._meta.kiro.settings``. KAS is the only member: it opened
# that channel (``KAS_CLIENT_CAPABILITIES``), and the runtime fills it at spawn
# with the settings the harness declares it reads: Tool Search, gated on the spawn
# agent's spec granting the ``tool_search`` loader, because KAS defers every MCP tool
# not on ``toolSearch.neverDefer`` whatever ``enabled`` says, so a spec without the
# loader is sent its MCP tools on that list. kiro-cli is not a member: it has no such
# channel and reads the overlay file instead.
# LIVE on KAS 0.66.70 (kiro-cli 2.35.1),
# ``test/fixtures/acp_frames/kas/client-meta-settings-live.jsonl``: an initialize
# carrying ``settings.toolSearch.neverDefer=["probe::probe_codeword"]`` made the
# probe tool's tool_call come back with ``_meta.kiro.toolOrigin: "client"``, where a
# control run with empty settings showed ``default``.
ACP_BACKENDS_CLIENT_META_SETTINGS = frozenset({ACP_BACKEND_KAS})

# Backends that reconcile an edited agent config into their RUNNING sessions: a
# file watcher on ``~/.kiro/agents`` and ``mcp.json`` restarts only the changed
# MCP servers, keeps the conversation, and applies the edit at the next turn
# boundary. Membership is what lets the dashboard's MCP writers SKIP the session
# reset they otherwise perform after a config change — so a wrong member here
# leaves a user's freshly installed server unmounted until they restart by hand,
# with nothing red to tell them why. :mod:`kiro_crew.mcp_hot_reload` owns the
# gate and additionally pins a version floor: the capability belongs to a
# kiro-cli release, not to the harness name alone.
#
# KAS is NOT a member: its MCP servers are broker stubs injected on
# ``session/new`` (:mod:`kiro_crew.acp.kas_agents`), so nothing on disk
# describes its running set for a watcher to reconcile against. It applies a
# config change live by a different mechanism -- re-injection over the wire at
# the next turn boundary -- which is its own set below
# (``ACP_BACKENDS_MCP_WIRE_REINJECT``), because "the harness watches a file" and
# "Crew re-sends the projection" are different properties with different
# failure modes, and a reader of THIS set must be able to rely on the file
# watcher it names. claude-agent-acp
# reads no agent file at all (``ACP_BACKENDS_SESSION_MCP_ARRAY``), and codex-acp
# has not demonstrated the capability — neither inherits it.
# opencode is not a member either, and its reason is unchanged by the mirror: its
# MCP set now comes from the ``session/new`` array, resolved per spawn, so there is
# still no file on disk a watcher could reconcile a RUNNING session against. A
# change takes effect on the next session, as it does for every array backend.
# pi is not a member: same reason, and its session has no Crew MCP set at all.
# deepseek is not a member: its MCP servers arrive as a ``session/new`` array, so its
# running set is described by the request that made the session and by no file.
# goose is not a member, on the same reason: its Crew MCP set is the ``session/new``
# array, so no file on disk describes a running session's set.
ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD = frozenset({ACP_BACKEND_KIRO})

# Backends whose RUNNING session takes a changed MCP server set by Crew RE-SENDING
# its projected agent over the wire, with the conversation kept. The other way a
# live session applies a config change without a reset; the file-watcher way is
# ``ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD`` above, and the dashboard's MCP writers
# skip their all-sessions reset when every live provider answers one OR the other.
#
# Membership is a MEASURED verb sequence, not a reading of the engine's schema.
# On KAS the projection travels as ``_meta.kiro.customAgents``, and the engine
# registers a session's batch exactly once: a ``session/set_mode`` re-sent with a
# new batch is answered ``{}`` and ignored, and a ``session/load`` of a session
# that is still resident is ignored the same way. What the engine DOES take is
# ``session/close`` on the resident session followed by ``session/load`` of the
# SAME session id carrying the new batch, then ``session/set_mode``: the engine
# replays the conversation it kept, the ``_kiro/tools/didChange`` after the
# activation lists the added server's tools (and omits a withdrawn one's), and
# the model's next turn reaches the new tool and recalls the earlier
# turns. Captured live on KAS 0.66.62 (kiro-cli 2.34.0's relay):
# ``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl`` (an added server,
# with the refused set_mode re-injection in the same session) and
# ``mcp-live-remove-live.jsonl`` (a withdrawn one). The bundle route runs the
# same engine over the same wire, so it shares the membership. Crew performs the
# sequence on a session marked by a dashboard MCP write, at that session's next
# turn boundary and never mid-turn (``acp/session_provider_mcp_reinject.py``),
# which is the same moment the file watcher applies an edit on kiro-cli.
#
# kiro-cli is NOT a member: it takes its agent at spawn (``--agent``) and reads no
# customAgents, so there is nothing to re-send, and its own watcher already does
# the job. Every array-backed host (``ACP_BACKENDS_SESSION_MCP_ARRAY``) is a
# non-member on the same evidence standard: none has been driven through a close
# and load of a resident session with a changed array, so none inherits a skip
# whose wrong grant leaves a server unmounted with nothing red to say why.
ACP_BACKENDS_MCP_WIRE_REINJECT = frozenset({ACP_BACKEND_KAS})

# Backends whose RUNNING session takes a changed MCP server set by Crew RELAUNCHING
# its process with the new launch-time MCP config and ``session/load``-ing the same
# session id, with the conversation kept. The third way a live session applies a
# config change without a reset, beside the file watcher
# (``ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD``) and the re-sent projection
# (``ACP_BACKENDS_MCP_WIRE_REINJECT``); the dashboard's MCP writers skip their
# all-sessions reset when every live provider answers one of the three.
#
# Membership is a MEASURED relaunch, not a reading of the CLI's flags. The Strands
# CLI reads its MCP servers once, from ``--mcp-config`` at launch, and refuses a
# non-empty ``session/new`` array in project mode, so nothing reaches a running
# process. A SECOND process launched with a changed ``--mcp-config`` and sent
# ``session/load`` of the same id (empty array) replays the saved conversation,
# answers ``{}``, and its next turn sees the new set with the earlier turns kept.
# Captured live on Strands CLI 0.7.0:
# ``test/fixtures/acp_frames/strands/mcp-relaunch-add-live.jsonl`` (a server
# added: its tool is offered and completes) and ``mcp-relaunch-remove-live.jsonl``
# (a server withdrawn: its tool is absent from the offer). Crew performs the relaunch
# on a client marked by a dashboard MCP write, at that session's next turn
# boundary and never mid-turn (``acp/relaunch_reload.py``): the stalled-child
# replacement ``ensure_ready`` already runs for a disposed session
# (``ACP_BACKENDS_RELOAD_DISPOSED_SESSION``), and the replacement's spawn re-reads
# the agent spec into a fresh ``--mcp-config`` file.
#
# Disjoint from both sets above: the process does not watch a file and takes no
# projection on a live session; the relaunch is the mechanism, with its own
# failure mode (a load that falls back to a fresh session).
#
# antigravity is NOT a member: it takes its MCP servers on each ``session/new``
# array (``ACP_BACKENDS_SESSION_MCP_ARRAY``) and reads none at launch, so a
# relaunch has no launch-time config to change, and none was captured. Outside all
# three sets, an MCP write resets its sessions.
# mimocode is a member on its own measured relaunch. ``mimo acp`` mounts the
# ``mcpServers`` array of each ``session/new`` and ``session/load``, and the
# replacement's spawn re-derives that array from the agent spec
# (``MimoCodeLaunch.resolve_spawn``). Driven live on 0.1.15, a SECOND process sent
# ``session/load`` of a first process's session with a changed array: an added
# server was started and its tool called with the earlier turns kept
# (``test/fixtures/acp_frames/mimocode/mcp-relaunch-add-live.jsonl``), and a
# withdrawn server was not started and its tool was not offered
# (``test/fixtures/acp_frames/mimocode/mcp-relaunch-remove-live.jsonl``).
ACP_BACKENDS_MCP_RELAUNCH_RELOAD = frozenset({ACP_BACKEND_STRANDS, ACP_BACKEND_MIMOCODE})

# Backends on which a per-template MCP addition reaches a session of a template
# Crew does NOT own (a third-party or other custom agent) without Crew writing into
# that template's spec file (``template_mcp_additions.merge_at_spawn``). The
# addition is merged into the spec as the session reads it at spawn: KAS takes the
# whole definition over the wire (``harness.kas.resolve_projected_spec``, captured live in
# ``test/fixtures/acp_frames/kas/saved-spec-live.jsonl``); claude and codex
# build their ``session/new`` array from ``session_mcp._session_spec_and_snapshot_for``,
# each with a live capture of a spec-declared server running in the session
# (``test/fixtures/acp_frames/claude/saved-spec-projection-live.jsonl``,
# ``test/fixtures/acp_frames/codex/saved-spec-projection-live.jsonl``). mimocode builds
# its array through the same read, captured live on 0.1.15
# (``test/fixtures/acp_frames/mimocode/saved-spec-projection-live.jsonl``).
# kiro-cli is not a member: it reads ``--agent`` off disk at spawn and has no
# per-session channel for a whole spec, and Crew never writes a spec it does not
# own. pi, deepseek, opencode, goose and copilot are handed the spec's servers too but
# have no live capture of a spec-declared server running, so none inherits the claim.
# Templates Crew owns (default, worker, conductors) are merged by their installer and
# reach every backend; this set is only about the others.
ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN = frozenset(
    {ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_MIMOCODE}
)

# Backends whose ``session/new`` array gives a custom agent (a user-level spec Crew
# did not write) Crew's own ``kirocrew-core`` and ``kirocrew-cron``: the read the
# shared translation resolves its spec with adds them when the mirror asks
# (``session_mcp.session_mcp_projection``), through the helper kiro-cli's skill view
# and KAS apply on their own paths (``acp.default_crew_servers``). These mirrors
# mount a server whole and apply no per-tool ``excludedTools``, so the helper adds no app
# server here and leaves out a default one an ``excludedTools`` entry may reach.
# Measured on claude-agent-acp 0.94.0 and codex-acp 2.3.0: a custom agent's chat
# called ``cron_list`` and ``artifact_list`` as Crew's default agent's did (on
# codex-acp, an enforced harness, ``kirocrew-cron`` answers only with the
# agent-socket pickup ``acp.ipc_pickup.PICKUP_SERVERS`` gives its element). The
# other array hosts read the same array but have no such measurement, so none
# inherits the claim.
ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY = frozenset({ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX})
