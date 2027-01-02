"""What an enrolled crew member's session may load and mount on each harness.

A saved spec verified at spawn, its per-tool limits, the per-session dispatch tools
and the member's own webview: four capabilities, each opted into per harness on its
own evidence (harness-parity H6).

One of the owners of the harness vocabulary in :mod:`kiro_crew.agent_sdk.backends`,
which re-exports every name defined here and is the import path callers use. Like that
module it is a leaf: nothing here imports ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.platform`` at module scope. ``scripts/check_harness_parity.py`` lists this file
in ``VOCABULARY_PATHS``, which is what lets its ``ACP_BACKEND*`` names be defined here.
"""

from __future__ import annotations

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)

# Backends that can verify an enrolled member's saved spec at spawn.
# Separate from session sharing and per-session dispatch (harness-parity H6):
# support for either does not establish saved-spec loading. kiro-cli reads the
# saved file at spawn (``--agent``). KAS is a member because the spec reaches it
# whole over the wire (``_meta.kiro.customAgents``, ``session/set_mode``). Claude
# and DeepSeek (one-process-per-session AcpClient path) and Codex (shared
# AcpRuntime path) confirm the consumed projection against the saved intent
# (``agent_capabilities_consumed.consumed_spec_matches``) after session creation.
# Each requires a live dedicated runtime before reporting a saved template.
# Claude's consumed projection is captured live on claude-agent-acp 0.115.0
# (``test/fixtures/acp_frames/claude/saved-spec-projection-live.jsonl``): the
# server the mirror projected out of a saved spec ran in the session. Codex's is
# captured live on codex-acp 2.15.0, the lane's pin
# (``test/fixtures/acp_frames/codex/saved-spec-projection-live.jsonl``): the
# element codex's mirror projected out of a saved spec, on a session armed
# read-only, answered the model's call with the server's own result after one
# permission request. DeepSeek rests on unit tests only.
# kiro-cli and KAS are captured live on kiro-cli 2.32.0 / KAS 0.66.43 with one probe
# spec whose only tool is an MCP server it declares:
# ``test/fixtures/acp_frames/kiro/saved-spec-live.jsonl`` (``--agent probe``) and
# ``test/fixtures/acp_frames/kas/saved-spec-live.jsonl`` (``customAgents`` plus
# ``session/set_mode``). kiro-cli reported ``probe`` as the current mode, KAS accepted
# ``set_mode probe``, and on both the model called the spec's server tool.
#
# pi is a member on the same confirmation, with no mirror behind it:
#
#   * the consumed spec is recorded -- pi has no mirror (``providers/mirrors/registry.py``
#     ``MIRRORS``), so ``AcpClient._resolve_session_mcp_servers`` takes the mirror-less
#     branch, and ``_mirrorless_member_mounts`` records ``_session_agent_spec`` from the
#     one ``session_mcp_projection`` parse its member mounts and zero-tool answer come
#     from. ``confirm_member_projection`` digests that parse against the saved intent,
#     so a spec edited after its save is refused with ``capability_runtime_unverified``;
#   * the projection is ``BROKER_ONLY``: of the servers a saved spec declares, only the
#     ones the shared gateway pools reach pi (all of them are absent with pooling off),
#     and on a member session those stubs pass the spec's ``tools`` allowlist from the
#     same parse (``_pooled_mcp_servers``), as a mirror's do, so a pooled server the
#     spec never references is not mounted beside it. The confirmation does not claim
#     the declared servers run. ``session_capabilities.runtime_view`` shows
#     the template applied only when every declared server is in the session's ready
#     report, so a declared server that did not reach pi leaves the pane unverified
#     (``capability_mcp_unreported``) instead of overstating what runs;
#   * pi is in ``ACP_BACKENDS_HONOR_ZERO_TOOL_BAN``, so a saved ``"tools": []`` refuses
#     pi's native tools too, and is not run wider than saved.
#
# ``test/fixtures/acp_frames/pi/saved-spec-projection-live.jsonl`` is a member session on
# pi-acp 0.0.36 over pi 1.11.0 whose saved spec the client confirmed after
# ``session/new``; the same drive with the spec edited after its save was refused.
#
# strands is NOT a member, although its mirror records the consumed spec and the
# confirmation passes (``test/fixtures/acp_frames/strands/saved-spec-projection-live.jsonl``,
# captured with no sandbox backend, so with no credential mask). A member session's
# ``kirocrew-core`` is a stdio Crew child inside the session's sandbox, and the enforced
# credential mask (``tool_gate.adapter_hidden_credential_dirs``) hides ``.local_secret``
# and ``run/`` from it, so its gateway-backed tools would be refused
# (``internal_secret_missing``). Fail closed until a host-side control-plane transport
# exists; letting the child read the credential widens the mask, which this set does
# not decide.
ACP_BACKENDS_MEMBER_CAPABILITIES = frozenset(
    {
        ACP_BACKEND_KIRO,
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_PI,
    }
)

# Backends of the set above that also honour a saved member spec's per-tool
# ``disabledTools`` on an MCP server. kiro-cli reads the field off the saved file.
# The KAS customAgents wire accepts the field and then discards it
# (``kas_agents._KAS_DISCARDED_ENTRY_KEYS``), so the projection carries each
# switched-off tool of a launched server as ``@<server>/<tool>`` in the agent's
# ``excludedTools`` instead (``kas_tool_limits.disabled_tool_exclusions``), the same
# carrier the crewmate worker's spec uses (``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS``).
# KAS tags each MCP tool ``@<server>/<tool>`` and drops a tool whose tag equals an
# ``excludedTools`` entry (``@kiro/agent`` 3.0.0 ``dist/server/acp-server.js``:
# the MCP tool wrapper's ``tags`` and the tool filter ``BM``). The live capture of
# that field is ``test/fixtures/acp_frames/kas/worker-kit-live.jsonl`` (KAS 0.66.58,
# a native tool withheld). claude re-expresses each switched-off tool as a
# ``permissions.deny`` rule in the settings Crew governs (``session_mcp_deny_rules``,
# spelled the way Claude Code names the tool, ``claude_mcp_names``), and a session
# whose settings Crew does not govern gets no MCP array at all, so the limit never
# rides on an ungoverned surface. Captured live on claude-agent-acp 0.115.0:
# ``test/fixtures/acp_frames/claude/member-tool-limits-live.jsonl`` (the authored
# seed) and ``member-tool-limits-inline-live.jsonl`` (the rules carried inline beside
# a project-owned file). Each switched-off tool, a dotted server and tool name
# included, stayed out of the model's tool list while its sibling asked and ran.
# A saved spec that uses ``disabledTools`` is refused before spawn on a non-member
# (``capability_tool_limits_unsupported``) rather than run wider than it was saved.
ACP_BACKENDS_MEMBER_TOOL_LIMITS = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE})

# Backends that honour a crewmate WORKER's single-tool limits. The worker's spec
# is built per session (``mate_worker.worker_session_spec``), with every tool the
# crewmate switches off rewritten into ``excludedTools``. KAS takes that whole
# definition over the wire (``_meta.kiro.customAgents``) and projects
# ``excludedTools``, so the limits hold. claude carries their MCP half and the
# native tools its ``tools`` list can withhold
# (``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS`` and
# ``ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS`` below), so a worker whose crewmate
# file excludes any other native entry or a wildcard is refused there before spawn
# (``capability_tool_limits_unsupported``). codex and pi carry the worker kit but
# not this: codex's worker capture proves no limit held, and pi has no per-tool
# deny channel, so a limited worker is refused on either the same way.
# KAS is captured live on KAS 0.66.58 (kiro-cli 2.33.1):
# ``test/fixtures/acp_frames/kas/worker-kit-live.jsonl``. A crewmate file's
# ``excludedTools [shell]``, carried in the worker's customAgents entry, withheld
# ``shell``: the model listed only the ``read`` tools.
ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS = frozenset({ACP_BACKEND_KAS})

# Backends that honour the MCP half of a crewmate WORKER's single-tool limits: a
# tool switched off with ``disabledTools``, and an ``@server/tool`` or ``@server``
# entry in the crewmate file's ``excludedTools``. A native-tool exclude (``shell``,
# ``fs_write``) or a wildcard is refused before spawn on a backend here unless it
# is in ``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS`` too, or the native tool is one
# ``ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS`` below carries
# (``mate_worker.uncarried_tool_limits_of``). KAS carries them as the worker spec's
# ``excludedTools``, as above (``test/fixtures/acp_frames/kas/worker-kit-live.jsonl``).
# claude carries them as ``permissions.deny`` rules
# derived from the worker's own per-session spec, keyed by the session
# (``session_mcp_crewmate.crewmate_worker_deny_rules``), in the settings Crew
# governs; a session whose settings Crew does not govern gets no MCP array at all.
# claude is captured live on claude-agent-acp 0.115.0:
# ``test/fixtures/acp_frames/claude/worker-tool-limits-live.jsonl``. A worker whose
# crewmate file switched off one tool by ``disabledTools``, excluded one by
# ``@server/tool`` and excluded a third server whole by ``@server``: none of those
# tools reached the model's tool list while their siblings asked and ran.
# kiro-cli is not here: it never runs a worker (``ACP_BACKENDS_MATE_WORKER_KIT``).
ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS = ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS | frozenset(
    {ACP_BACKEND_CLAUDE}
)

# Backends that honour a crewmate WORKER's native-tool excludes (``shell``,
# ``fs_write``, ``@builtin/<tool>``, a tag such as ``write``). KAS carries them in
# the worker spec's ``excludedTools``, as above
# (``test/fixtures/acp_frames/kas/worker-kit-live.jsonl``). claude carries each one
# its built-in table maps (``claude_worker_tools.CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL``)
# as an allow-list: the worker's session gets only the built-ins of the native
# tools it keeps as its ``tools`` option, so a built-in the table does not list is
# withheld too. Any other native entry (``use_aws``, a bare ``@builtin``, a glob)
# is still refused before spawn. claude is captured live on claude-agent-acp 0.115.0
# with Claude Code 2.1.333:
# ``test/fixtures/acp_frames/claude/worker-native-tool-limits-live.jsonl``. A worker
# excluding ``shell`` and ``fs_write`` was offered no command-running or
# file-writing built-in while ``Read`` and ``Grep`` ran, its deferred MCP tool
# loaded and ran, and a subagent it started had the same tools.
# kiro-cli is not here: it never runs a worker (``ACP_BACKENDS_MATE_WORKER_KIT``).
# The covered entries are read off claude's table, so another member needs its own
# table and a per-backend reading.
ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS = ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS | frozenset(
    {ACP_BACKEND_CLAUDE}
)

# Backends that carry a crewmate WORKER's per-session spec (its kit): a spec built
# per session from the worker base plus that crewmate's own file
# (``mate_worker.worker_session_spec``), never one read off disk by name. KAS takes
# it over the wire (``_meta.kiro.customAgents``); claude and codex build their
# ``session/new`` MCP array from ``session_mcp_projection``, which reads it by the
# session key (each mirror hands the key down). pi has no mirror: Crew's own
# resolver reads the same projection by the key and hands the worker's servers to
# pi's gate extension (``AcpClient._mirrorless_member_mounts``). deepseek builds its
# array the same way but has no live capture of it, so it is not here yet. kiro-cli is a member
# chat backend but is not here: it reads
# ``--agent`` off disk at spawn from ``~/.kiro/agents/``, where the worker spec is not,
# and has no per-session channel. A worker allocated anywhere else is refused before
# spawn (``capability_harness_unsupported``).
# KAS is captured live on KAS 0.66.58 (kiro-cli 2.33.1):
# ``test/fixtures/acp_frames/kas/worker-kit-live.jsonl``. A worker base with
# tools ``read`` and ``shell``, merged with a crewmate file that adds a prompt and
# excludes ``shell``, ran with only the ``read`` tools and followed the added prompt.
# claude is captured live on claude-agent-acp 0.115.0:
# ``test/fixtures/acp_frames/claude/saved-spec-projection-live.jsonl``. The server a
# spec declares, projected into the ``session/new`` array, ran in the session; the
# worker's spec reaches claude through that same array.
# codex is captured live on codex-acp 2.15.0:
# ``test/fixtures/acp_frames/codex/worker-kit-live.jsonl``. A worker session's array,
# built by ``codex_projection`` with the worker's session key, carried the server its
# crewmate's file adds (the bare base carries none), and the worker called it and
# answered as the crewmate's prompt, carried in its context block, told it to.
# pi is captured live on pi-acp 0.0.36 spawning pi 1.11.0:
# ``test/fixtures/acp_frames/pi/worker-kit-live.jsonl``. A worker session's
# per-session MCP handoff, composed by ``AcpClient(acp_backend="pi")`` for the
# worker's session key, carried the server its crewmate's file adds (the same
# resolve with no key carries none), and the worker called it through the gate and
# answered as the crewmate's prompt, carried in its context block, told it to.
# strands is NOT here, for the reason it is outside ``ACP_BACKENDS_MEMBER_CAPABILITIES``:
# the worker's ``kirocrew-core`` would run inside the sandbox with the gateway
# credential hidden by the enforced mask, so its control plane would be refused. A
# worker allocated on strands is refused before spawn (``capability_harness_unsupported``).
ACP_BACKENDS_MATE_WORKER_KIT = frozenset(
    {ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI}
)

# Backends of the set above whose worker gets its prompt only from the
# ``[AGENT SYSTEM PROMPT]`` context block: their mirrors project no spec prompt
# (``Concern.PROMPT`` is ``WITHHELD``), so the block carries the worker's own
# principles and its crewmate's prompt (``context_assembly.agent_spec
# ._crewmate_worker_prompt``). claude and codex are both here, and so is pi, which
# has no mirror and reads no Crew spec prompt at all
# (``test/fixtures/acp_frames/pi/worker-kit-live.jsonl``: the crewmate's sentence
# reached the model in the block). KAS is not: its wire spec already carries both,
# so its block stays the base.
ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT = frozenset(
    {ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI}
)

# Backends that can mount a DIFFERENT MCP tool set on one session than the
# on-disk agent template declares — the capability crew-member dispatch rides
# on. claude-agent-acp takes the whole server list as a per-session
# ``session/new`` ``mcpServers`` array; the KAS engine takes the full agent
# definition over the wire (``_meta.kiro.customAgents``). kiro-cli v2 reads
# the template from disk at spawn and exposes no wire channel, so a member
# session on it stays a plain chat: the dispatch tools are simply not
# mounted, never mounted-and-refused.
#
# codex-acp is a member, and both things membership requires hold:
#
#   * the per-session mount exists -- ``providers/mirrors/codex.py`` projects the
#     whole array onto ``session/new`` (codex is in
#     ``ACP_BACKENDS_SESSION_MCP_ARRAY``), so the dispatch element rides the same
#     channel the session's own servers do;
#   * the session is GATED -- codex's routing is ``SESSION_CONFIG``, one of the
#     three mechanisms in ``tool_gate.ENFORCED_ROUTINGS``, so a session that cannot
#     arm ``mode=read-only`` is REFUSED before its first prompt. That is
#     structurally stronger than claude's ``settings.local.json`` ownership check,
#     which covers a routing this core declares and does not enforce.
#
# Captured live on codex-acp 2.15.0, the lane's pin:
# ``test/fixtures/acp_frames/codex/member-dispatch-live.jsonl``. With the member
# entry as the session's one ``session/new`` element and ``mode`` set to
# ``read-only``, the model's ``session_status`` call raised one permission request
# and then reached the server, which answered it (it refuses, as it cannot reach
# the gateway to read the probe key's tool policy).
#
# Membership is a DECISION on top of those two rather than a consequence of them:
# mounting session control into a codex DM thread is a capability separate from
# giving a codex session the tools its own agent spec declares. The decision is
# that a member DM thread on codex holds the session-control tools.
#
# Membership un-withholds nothing, because the entry is Crew's OWN.
# ``mirrors.identity.identity_bound_crew_servers`` keeps the dashboard server out of
# the projection, and that withhold judges SPEC-DESCRIBED elements: one the agent
# file names carries no session identity and answers ``identity_unattested`` to
# every call. The dispatch entry comes from
# ``members.member_dispatch_session_server`` carrying this session's key and its
# signed stub token, the same way the projection rebuilds the control plane.
#
# opencode is a member, and it holds the same two things:
#
#   * the per-session mount exists -- opencode is in
#     ``ACP_BACKENDS_SESSION_MCP_ARRAY`` and ``providers/mirrors/opencode.py``
#     projects the array onto ``session/new``, so the dispatch element rides the
#     channel the session's own servers ride. The harness reads no agent file of
#     Crew's, so that array is the ONLY channel any tool set reaches it on;
#   * the session is GATED -- its routing is ``VERIFIED_SEEDED_SETTINGS``, one of
#     the three mechanisms in ``tool_gate.ENFORCED_ROUTINGS``. The value is seeded
#     on ``OPENCODE_CONFIG_CONTENT`` and READ BACK from the harness's own config
#     resolution before the first prompt, so a session that cannot establish the
#     asking posture is REFUSED rather than run. The read-back is what makes this
#     routing VERIFIED rather than merely seeded, and it is the whole of the
#     difference from claude's.
#
# H6 is explicit that supporting one harness establishes nothing about another, so
# the decision above is codex's alone and this membership carries its own: a member
# DM thread on opencode holds the session-control tools.
#
# Captured through ``AcpClient`` on opencode 1.19.6, the lane's pin:
# ``test/fixtures/acp_frames/opencode/member-dispatch-live.jsonl``. On a member key
# the client appended the entry, the model's ``session_status`` call raised a
# permission request, and once approved the server answered it.
#
# The mount asks for no owned permission file here, and must not: the client's
# fallback answers for an UNENFORCED routing alone (``tool_gate.is_enforced`` is true
# for this one), and ``providers/mirrors/opencode.py`` documents
# ``permission_surface_owned`` as accepted-and-ignored for that same reason -- the
# flag stands in for a read-back this harness performs, and no opencode session owns
# a ``settings.local.json`` to satisfy it with.
#
# Membership un-withholds nothing, for the reason it un-withholds nothing on codex:
# ``mirrors.identity.identity_bound_crew_servers`` keeps the dashboard server out of
# the SPEC projection, because an element the agent file names carries no session
# identity, while the entry mounted here is Crew's own and carries this session's key
# and its signed stub token.
#
# One restriction the mount must NOT step over: switching off a tool of the dashboard
# server. This harness carries it as a ``deny`` rule in the permission config Crew
# seeds (``registry.PerToolDeny.SETTINGS_FILE``), so the mount keeps its server and the
# harness hides the tool. Where that rule did not come out in force -- a lower config
# source outranked it -- the projection names the server in ``unhonoured_servers`` and
# ``AcpClient._member_mount_withheld`` withholds the mount, so that thread runs as plain
# chat rather than reaching a tool the operator switched off.
#
# Switching that server off WHOLE (``disabled``) is a stronger rule and carries no
# backend condition, because the form has no per-call spelling for any harness to
# refuse by (``acp.session_mcp.session_mcp_disabled_servers``). It binds on BOTH paths
# that compose a session's array -- ``AcpClient``'s, which claude, opencode, mimocode,
# goose, deepseek and pi take, and ``AcpRuntime``'s create and resume paths, which
# codex and KAS take -- so the operator's switch-off reaches a member session
# whichever one runs.
#
# goose is a member, and it holds the same two things opencode does:
#
#   * the per-session mount exists, on a RECORDED ROUND TRIP rather than on an
#     advertisement -- ``test/fixtures/acp_frames/goose/mcp-stdio-mount-live.jsonl``
#     (measured on goose 1.64.0) carries one ``session/new`` element shaped as
#     ``acp.session_mcp`` emits, and the named child is asked ``initialize``,
#     ``notifications/initialized``, ``tools/list`` and ``tools/call`` with the tool's
#     own result coming back. So the element is MOUNTED and its tools are REACHABLE,
#     not merely accepted. The harness reads no agent file of Crew's, so that array is
#     the ONLY channel any tool set reaches it on;
#   * the session is GATED -- its routing is ``VERIFIED_SEEDED_SETTINGS``, one of the
#     three mechanisms in ``tool_gate.ENFORCED_ROUTINGS``. The asking mode is seeded on
#     the environment and READ BACK off the ``session/new`` response before the first
#     prompt, so a session that cannot establish the asking posture is REFUSED rather
#     than run.
#
# H6 again: opencode's membership establishes nothing here, so both facts are held for
# THIS harness. The mount asks for no owned permission file, and must not: the client's
# fallback answers for an UNENFORCED routing alone (``tool_gate.is_enforced`` is true for
# this one), and ``providers/mirrors/goose.py`` documents ``permission_surface_owned`` as
# accepted-and-ignored for that same reason -- the flag stands in for a read-back this
# harness performs, and no goose session owns a ``settings.local.json`` to satisfy it
# with.
#
# One thing is goose's ALONE, and it is why this membership carries a test of its own:
# goose is the only member of ``ACP_BACKENDS_META_IDENTITY``, so it is the only member
# whose every tool approval runs ``AcpClient._refuse_identity_drift``. That refusal
# judges a call's trusted server name against the names Crew PLACED on this session's
# array plus the harness's own builtin extension -- and the dashboard server is neither
# a builtin nor named by the agent template. It passes because both halves read the
# SAME array: the mount is appended inside ``_resolve_session_mcp_servers``, whose
# result is the cache ``_foreign_mcp_identity`` enumerates, so a server this session
# mounted is a placed server by construction. The identity goose reports for it is the
# element's own name (``_meta.goose.toolCall.extensionName``, the field the mount
# fixture pins for ``crew-probe``), so a dispatch call arrives as a placed server
# rather than as a drifted one.
#
# The per-tool rule binds here: this harness's declared ``registry.PerToolDeny`` is
# ``RELAY``, so the mount starts through Crew's relay, which hides a switched-off
# dashboard tool (``acp.mcp_relay_launch``).
#
# pi is a member, on the same two facts held for THIS harness:
#
#   * the per-session mount exists, on a RECORDED ROUND TRIP --
#     ``test/fixtures/acp_frames/pi/mcp-stdio-mount-live.jsonl``: one stdio element
#     the client composed reaches pi through the gate extension's handoff file (the
#     adapter drops the wire array), pi's built-in MCP support registers it, and the
#     named child is asked ``initialize``, ``tools/list`` and ``tools/call`` with the
#     tool's own result coming back. The member mount is one more element in that
#     same composition: ``_mirrorless_member_mounts`` builds it, and
#     ``acp.harness.pi.pi_mcp_handoff_payload`` carries it, env included;
#   * the session is GATED -- its routing is ``VERIFIED_GATE_EXTENSION``. Crew's
#     extension raises a confirm dialog for every tool call, MCP calls included, and
#     the harness's own command registry is READ BACK before the first prompt, so a
#     session that cannot establish it is REFUSED rather than run.
#
# pi has no mirror, so a narrowed dashboard tool withholds the whole mount and the
# thread runs as plain chat. And a same-named server in pi's own
# ``mcp.json`` outranks the registration, so the gate extension refuses that name's
# tools rather than let another command answer for session control.
# deepseek is a member, and it holds the same two things goose does:
#
#   * the per-session mount exists, on a RECORDED ROUND TRIP --
#     ``test/fixtures/acp_frames/deepseek/mcp-stdio-mount-live.jsonl`` carries one
#     ``session/new`` element shaped as a broker stub, and the named child is asked
#     ``initialize``, ``tools/list`` and ``tools/call`` with the tool's own result
#     coming back. The harness reads no agent file of Crew's, so that array is the
#     ONLY channel any tool set reaches it on;
#   * the session is GATED -- its routing is ``VERIFIED_GATE_EXTENSION``, one of the
#     mechanisms in ``tool_gate.ENFORCED_ROUTINGS``. Crew's plugin answers every tool
#     call, MCP calls included, with ``ask``, and its load marker is READ BACK before
#     the first prompt, so a session that cannot establish it is REFUSED rather than
#     run.
#
# H6 again: goose's membership establishes nothing here, so both facts are held for
# THIS harness. The decision is that a member DM thread on deepseek holds the
# session-control tools.
#
# deepseek's array is built by its mirror (``providers/mirrors/deepseek.py``),
# which places the spec's servers and the pooled broker stubs, and the member
# mounts are appended to it as on every client-composed mirrored backend. No
# per-tool deny path is verified for dsh, so Crew's relay hides a switched-off
# dashboard tool on the mount (``PerToolDeny.RELAY``). ``disabled`` binds as it does
# on every backend. And an element whose command cannot start fails the WHOLE
# session here (``mcp-stdio-rollback-live.jsonl``), so an entry that does not
# resolve is never placed (``member_dispatch_session_server`` answers ``None``).
#
# strands is NOT in this set, and a Bot's chat on it still mounts session control
# where the gateway serves an agent socket: ``member_dispatch_backends`` below adds it
# when it is asked, and carries the argument. A set is one value in every process, and
# this one stays what it was, so every reader of it answers for strands as before.
#
# WHERE the mount happens differs by backend, and opencode's is the client's.
# ``AcpClient._append_member_dispatch_server`` serves the backends whose array the
# CLIENT composes -- claude's, opencode's, mimocode's, goose's, deepseek's and pi's --
# while codex and KAS are served by
# ``AcpRuntime``: codex's array comes from ``AcpRuntime._mirrored_session_mcp`` and
# ``create_session`` / ``load_session`` append the entry themselves, on a non-empty
# ``member_session_key``. That key is where membership is read
# (``providers/acp_runtime_start.py`` ``_member_session_key``), which is why adding a backend here
# is the whole of the change for a runtime-served harness. Both establishment paths
# carry it, because ``session/load`` re-initializes a session's MCP servers and a
# resume that skipped the append would strip a member thread of its tools
# mid-conversation.
#
# The client path's own PRECONDITION is read from the routing rather than from one
# harness's flag: ``tool_gate.is_enforced``. A harness whose routing this core
# enforces needs nothing further -- an ungated session never reaches a prompt. A
# harness whose routing is declared-but-unenforced (claude) additionally needs Crew
# to OWN the session's native permission file, because a tool pre-approved in a file
# Crew does not own never sends ``session/request_permission`` and Crew's gate never
# fires. Reading the flag for a harness whose mirror documents it as
# accepted-and-ignored would withhold every member's tools on a condition that
# cannot describe that backend.
#
# KAS is captured live on KAS 0.66.43: ``test/fixtures/acp_frames/kas/member-dispatch-live.jsonl``.
# With the member entry on ``session/new`` and the ``member_dispatch=True`` projection, the
# model called ``@kirocrew-dashboard/session_status`` with no permission request, and the
# server answered it (``identity_unattested``, as the probe key names no live session).
#
# mimocode is a member on the client path's precondition, held for this harness: its
# array is the one its mirror composes in ``AcpClient`` (a stdio element was mounted
# and called on 0.1.15), its routing is enforced, and a narrowed server is narrowed
# by a deny rule in the seed rather than withheld whole (``PerToolDeny.SETTINGS_FILE``).
#
# antigravity is a member on the two preconditions, argued on its own evidence:
# * its array is composed in ``AcpClient`` via ``AntigravityMirror``
#   (``ACP_BACKENDS_SESSION_MCP_ARRAY``; a stdio server mounted via ``session/new``
#   ``mcpServers`` was called end-to-end on Antigravity 1.4.4 in
#   ``test/fixtures/acp_frames/antigravity/turn-live-mcp.jsonl``), and
#   ``_with_own_ipc_pickups`` attaches agent-socket identity pickups to the child;
# * its routing (``Routing.SESSION_CONFIG``, ``mode=default`` read back before any prompt,
#   with unasked MCP calls caught by the tripwire) is enforced
#   (``tool_gate.is_enforced``).
# A narrowed or disabled server is still withheld on ``session_projection`` through
# ``AcpClient._append_member_dispatch_server``.
ACP_BACKENDS_MEMBER_DISPATCH = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_PI,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Backends a crew member's OWN WEBVIEW may be mounted into (``kirocrew-panel``:
# ``panel_publish``, ``panel_templates``).
#
# Its own set, and its own argument, because H6 requires membership to be opted
# into PER CAPABILITY: supporting session control establishes nothing about the
# panel, so reusing ``ACP_BACKENDS_MEMBER_DISPATCH`` would grant a distinct
# capability on evidence gathered for a different one. The two memberships happen
# to coincide today; what must not coincide is the DECISION, and a backend added
# to one set does not join the other.
#
# The panel asks a SMALLER question than session control does, which is why every
# dispatch-capable harness also clears this one. Session control needs a
# server-side ownership fence (``created_by``) to bound which OTHER sessions a
# member may drive; the panel reaches no other session at all. ``panel_publish``
# takes no crew or session argument, resolves the publishing crew strictly from
# the calling session, and refuses a subagent, so the worst an auto-approved call
# can do is rewrite the caller's own drawer. What the panel still needs is exactly
# what makes an approval-free grant safe to project at all, and it is the same
# two preconditions the dispatch set is argued on:
#
# * a session-level ``mcpServers`` array this core composes, so the element can
#   carry the session identity the panel server's tool-policy read demands --
#   ``ACP_BACKENDS_SESSION_MCP_ARRAY`` for the client-composed harnesses, and
#   ``AcpRuntime``'s own array for codex and KAS; and
# * a permission surface Crew either gates (``tool_gate.is_enforced``) or owns
#   (claude's ``settings.local.json``), so a verb Crew did not grant is not
#   silently pre-approved in a file Crew does not write.
#
# deepseek is a member on the two preconditions above, held for THIS harness: its
# array is one this core composes (its mirror, in ``AcpClient``), and its
# routing (``Routing.VERIFIED_GATE_EXTENSION``) is enforced. The decision is that a
# member session on deepseek gets a panel.
#
# pi is a member on the same two preconditions, held for THIS harness and on its own
# evidence (H6), not on its session-control membership:
#
# * the array is one this core composes: pi has no mirror, so
#   ``AcpClient._mirrorless_member_mounts`` builds it, and the panel entry rides the
#   gate extension's handoff file (``acp.harness.pi.pi_mcp_handoff_payload``) with its
#   identity env intact, because pi-acp drops the wire array;
# * its routing (``Routing.VERIFIED_GATE_EXTENSION``) is enforced: every call, MCP
#   included, raises the extension's confirm dialog, and the read-back refuses a
#   session that cannot load it.
#
# The mount is driven, not inferred:
# ``test/fixtures/acp_frames/pi/member-panel-mount-live.jsonl`` is a member DM session
# key on pi-acp 0.0.36 over pi 1.11.0, in which the client's own resolver composed the
# panel element, pi registered ``kirocrew-panel`` from the handoff and listed its
# tools, the model's ``panel_publish`` call asked ``session/request_permission``
# through the gate first, and the panel server's own answer reached the turn: the
# identity the handoff carried reached the gateway, which refused to vouch for a
# session it had not created (that host can run no gateway pi session, having no
# sandbox backend). Like deepseek, a narrowed panel tool withholds the whole mount (no
# mirror, so no per-tool deny channel), and ``agent.crew_panel: false`` withholds it
# outright.
#
# strands is NOT a member, although a Bot's chat on it mounts session control where
# an agent socket is served (``member_dispatch_backends`` below) and the panel entry
# would authenticate the way that entry does (an agent-socket pickup; ``kirocrew-panel`` is
# in ``acp.ipc_pickup.PICKUP_SERVERS``). What keeps it out is the other mount this set
# decides: ``acp.member_goal_mount`` reads this set to append ``kirocrew-mate`` to a
# Bot's chat on a user's own agent, and that server gets no pickup and redeems none,
# so under the enforced credential mask it would hold no credential. Joining would
# list a tool that cannot work. It joins once that server has one under the mask.
#
# kiro is excluded and cannot be added by this set alone: a member session's key is
# what every mount reads, and ``providers/acp_runtime_start.py`` ``_member_session_key`` gates
# that key on ``ACP_BACKENDS_MEMBER_DISPATCH``. So this set decides whether a
# member session that EXISTS gets a panel; whether one exists at all is that
# gate's decision, and a backend must clear both.
#
# mimocode is a member on the two preconditions above, held for THIS harness as for
# deepseek: its array is one this core composes (its mirror, in ``AcpClient``), and
# its routing (``Routing.VERIFIED_SEEDED_SETTINGS``) is enforced.
#
# antigravity is a member on the same two preconditions, held for THIS harness on its
# own evidence (H6) rather than inherited from dispatch: ``AcpClient`` composes its
# ``mcpServers`` array via ``AntigravityMirror`` (``ACP_BACKENDS_SESSION_MCP_ARRAY``)
# and attaches its panel IPC pickup through ``_with_own_ipc_pickups``, while its
# enforced ``Routing.SESSION_CONFIG`` permission surface prevents ungranted verbs
# from pre-approving themselves; a narrowed or disabled panel server stays withheld in
# ``AcpClient._append_member_panel_server``.
ACP_BACKENDS_MEMBER_PANEL = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_PI,
        ACP_BACKEND_ANTIGRAVITY,
    }
)


# strands mounts session control in a member DM session too, but only where the server
# it mounts can hold a credential, so it is asked for below and not listed in a set.
#
# The two facts ``ACP_BACKENDS_MEMBER_DISPATCH`` asks for hold: the per-session mount is
# a RECORDED ROUND TRIP (``test/fixtures/acp_frames/strands/mcp-stdio-mount-live.jsonl``;
# the member mount is one more element ``acp.harness.strands.strands_mcp_config`` writes
# into the ``--mcp-config`` launch file, env included), and the session is GATED
# (``VERIFIED_GATE_EXTENSION``, its load marker read back before the first prompt).
#
# The credential is the third, and it is not one value everywhere. The entry is a stdio
# ``kirocrew mcp-dashboard`` child inside the session's sandbox, where the enforced
# credential mask (``tool_gate.adapter_hidden_credential_dirs``) hides ``.local_secret``
# and ``run/``. The mask is unchanged, so the child's only credential is the one-time
# pickup ``acp.ipc_pickup.with_ipc_pickups`` puts on its element, and that function
# issues one only while this process serves an agent socket
# (``dashboard.agent_ipc.agent_socket_bound``). Native Windows never binds one, and
# elsewhere the bind can fail (``agent_ipc.start_agent_site``) and the gateway runs on.
# With no socket the server would be listed and refused, so strands is then outside and
# every answer is the set's: nothing composed, nothing recorded, at any moment of a launch.
#
# This does not put a Bot on strands (``crewmate_inherited_backend`` below: only a
# stored ``agent.member_acp_backend`` routes a Bot's chat here), and a Bot's worker
# never mounts through it: ``mate_worker_conducts.start_mounts_session_control`` reads
# the set alone, and a worker on strands is refused before spawn.
def member_dispatch_backends() -> frozenset[str]:
    """The backends whose member DM sessions mount session control, asked of THIS process now.

    ``ACP_BACKENDS_MEMBER_DISPATCH``, and strands too while this process serves an
    agent socket off native Windows (the comment above) and is not pid 1, whose
    pickups the server's client drops. The composer that mounts the
    server (``AcpClient._append_member_dispatch_server``) and the context builder's
    answer for a member with no live session (``context._member_backend_can_dispatch``)
    ask this in place of the set; the card line asks the set, then this. Nothing is
    kept: a reader before the bind, after a failed bind, in a gateway that is pid 1,
    or in a process that is not the gateway gets the set's answer.
    """
    # Inside the function: this module is a leaf (see its docstring).
    import os
    import sys

    from kiro_crew import platform_compat

    # Looked up, not imported: a process that never loaded the module that binds the
    # socket has bound none (a CLI, an MCP server child), and pays no import for the
    # answer. Windows is asked too because the Strands launch file there leaves out an
    # element whose env carries a value (``acp.harness.strands.windows_mcp_split``).
    agent_ipc = sys.modules.get("kiro_crew.dashboard.agent_ipc")
    if platform_compat.IS_WINDOWS or agent_ipc is None or not agent_ipc.agent_socket_bound():
        return ACP_BACKENDS_MEMBER_DISPATCH
    # The pickup step writes this process's pid beside the pickup
    # (``acp.ipc_pickup.with_ipc_pickups``), and the server's pickup client keeps a
    # pickup only when that pid is above 1 (``agent_ipc_client.take_pickup``). A gateway
    # that is pid 1, a container's first process, serves a socket its sessions'
    # servers never redeem on, so strands is outside there too.
    if os.getpid() <= 1:
        return ACP_BACKENDS_MEMBER_DISPATCH
    return ACP_BACKENDS_MEMBER_DISPATCH | {ACP_BACKEND_STRANDS}


def crewmate_inherited_backend(main_backend: str) -> tuple[str, bool]:
    """The backend a Crew bot inherits from ``agent.acp_backend``, and whether it fell back.

    *main_backend* is the resolved ``agent.acp_backend`` runtime id. A Crew bot with no
    pin of its own and no stored ``agent.member_acp_backend`` runs on it when it can:
    a Crew bot needs a saved spec (``ACP_BACKENDS_MEMBER_CAPABILITIES``), its
    per-session dispatch tools (``ACP_BACKENDS_MEMBER_DISPATCH``), and, because its
    workers run on the same backend, the worker kit (``ACP_BACKENDS_MATE_WORKER_KIT``,
    which ``mate_worker.worker_kit_backend_refusal`` enforces). A backend outside any
    of them cannot carry one, so the Crew bot runs on KAS instead, with the second
    value ``True`` so the caller logs and shows why (harness-parity H3); where a
    policy denies KAS, ``config.loader_builders._read_backend_choice`` decides where
    it lands instead. The
    worker-kit check is what keeps an inherited deepseek from refusing
    every worker the Crew bot opens. Kiro CLI reads as KAS, as a
    stored ``member_acp_backend`` of ``kiro`` does: KAS is the Kiro backend that
    carries the dispatch tools. That is a remap, not a fallback.

    No new grant: membership is the existing sets, unchanged. An explicit pick
    (a pin, a stored ``member_acp_backend``) is never judged here.
    """
    if main_backend == ACP_BACKEND_KIRO:
        return ACP_BACKEND_KAS, False
    if (
        main_backend in ACP_BACKENDS_MEMBER_CAPABILITIES
        and main_backend in ACP_BACKENDS_MEMBER_DISPATCH
        and main_backend in ACP_BACKENDS_MATE_WORKER_KIT
    ):
        return main_backend, False
    return ACP_BACKEND_KAS, True
