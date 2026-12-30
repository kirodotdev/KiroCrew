"""How a harness is made to ask before a tool runs, and which of its requests Kiro
Crew answers.

The routing mechanism per harness and the data each mechanism needs (the session
config option, the seeded setting, the gate extension's probe and read-back), the
lookups that fail closed on an unknown id, and the memberships on the same
permission path: Side Chat's read-only tools, the fail-closed classification of a
tool call, a kindless permission frame, and the requests the reader loop answers
for the child -- an access token, a consent URL, the hook calls -- with the spec
hooks Crew fires itself.

One of the owners of the harness vocabulary in :mod:`kiro_crew.agent_sdk.backends`,
which re-exports every name defined here and is the import path callers use. Like that
module it is a leaf: nothing here imports ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.platform`` at module scope. ``scripts/check_harness_parity.py`` lists this file
in ``VOCABULARY_PATHS``, which is what lets its ``ACP_BACKEND*`` names be defined here.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import FrozenSet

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

# Backends on which a Side Chat turn may EXECUTE read-only tools under
# ``ToolApprovalPolicy.READ_ONLY``. A harness's own pre-approval store is invisible
# to the host gate, so a call it pre-approves would run with no READ_ONLY decision
# and no SEL row. Each member starts its side session in a shape where no
# pre-approval can reach a write, and every call it does not refuse itself asks:
#
# * kiro-cli: bound to a derived ``<agent>--readonly`` spec
#   (``dashboard/side_readonly_spec``) whose emptied grants make every call kiro-cli
#   does not run natively ask. Captured on kiro-cli 2.34.0
#   (``test/fixtures/acp_frames/kiro/side-read-only-live.jsonl``): ``execute_bash``
#   and ``fs_write`` asked and a rejected write left no file; ``fs_read`` and
#   ``grep`` inside the session cwd ran natively.
# * KAS: takes the derived spec over the wire (``acp.kas_agents`` projects it into
#   ``customAgents``) with its ``permissions`` block emptied. Captured on KAS 0.66.43
#   (kiro-cli 2.32.0, ``test/fixtures/acp_frames/kas/side-read-only-live.jsonl``):
#   with a base spec pre-approving them, ``read_file``, ``grep_search``,
#   ``run_command`` and ``fs_write`` all asked, and a rejected write left no file.
#   An ``allow_always`` answer does not outlive its session (probe quoted, not
#   committed). The gate proves reads as on kiro-cli: a shell command from
#   ``_meta.kiro.command``, a read or search from ``_meta.kiro.toolId`` under its
#   kiro-cli name (``read_file``/``list_directory`` -> ``fs_read``, ``grep_search``
#   -> ``grep``, ``file_search`` -> ``glob``). No lane re-runs this capture.
# * claude-agent-acp: its settings cannot be emptied from outside, so the session
#   gets only the read built-ins, no MCP server, settings hooks disabled, an
#   ``ask`` rule on each read built-in and ``deny`` rules on the host's sensitive
#   paths, pinned to ``default`` mode (``AcpClient._claude_session_meta``,
#   ``_pin_claude_starting_mode``). No write tool exists for an allow rule to
#   pre-approve, and the ``ask`` rules override ``default`` mode's silent in-cwd
#   reads. Captured on claude-agent-acp 0.115.0
#   (``test/fixtures/acp_frames/claude/side-read-no-ask-live.jsonl`` and
#   ``side-read-ask-live.jsonl``): without the rules four in-cwd reads ran unasked;
#   with them all five asked. Its routing (``Routing.SEEDED_SETTINGS``) is declared
#   but not enforced by this core.
# * goose: its pre-approval store is ``permission.yaml``, whose
#   ``user.always_allow`` tools run unasked in ``approve`` mode. The side session
#   gets its own goose home (``GOOSE_PATH_ROOT``,
#   ``acp.harness.goose.build_side_goose_root``): the user's config linked in except
#   ``permission.yaml``, ``config.yaml`` copied with ``extensions`` replaced by
#   ``summon`` and ``extensionmanager`` switched off, no MCP server. Measured on goose 1.61.1: with ``permission.yaml`` allowing ``shell``,
#   ``tree``, ``analyze`` and ``read_image``, every tool called on the separate home
#   asked and a rejected ``shell`` write left no file; on the user's home the same
#   call ran unasked. A read is proved only from the (extension, tool) pairs
#   ``("developer", "tree")`` and ``("developer", "read_image")``
#   (``acp.harness_tool_names.GOOSE_READ_ONLY_BUILTINS``); a server named
#   ``developer`` serving ``tree`` is stated ``developer__tree`` and is not proven.
#   The shell stays refused, so a goose side turn lists folders and views images.
#   POSIX hosts only (``acp.harness.goose.side_home_supported``).
# * deepseek: not through ``DSH_PERMISSION_MODE``, which denies instead of asking
#   and so leaves no READ_ONLY decision or SEL row. Crew's verified gate plugin
#   turns every stock dsh ``tools/pre-execute`` allow into ``ask``.
#   Captured on dsh 0.2.2-rc.5 with the composed plugin
#   (``test/fixtures/acp_frames/deepseek/side-read-only-live.jsonl``): ``read``,
#   ``grep``, ``glob``, ``write``, ``bash`` and an unknown ``mcp__probe__read`` all
#   asked; rejected writes and commands left no file. Only stock dsh-owned
#   ``read``, ``grep`` and ``glob`` calls with absolute targets may be approved;
#   unknown, shadowed, MCP and command tools fail closed.
# * strands: no pre-approval store in project mode. Crew's gate module
#   (``agent_sdk/gate_extensions/strands``) raises one interrupt per tool call,
#   naming the tool's owner. Captured on Strands CLI 0.7.0
#   (``test/fixtures/acp_frames/strands/side-read-only-live.jsonl``): the built-in
#   ``read`` of an absolute path ran; ``shell`` running ``ls`` and ``write`` were
#   refused and left no file. No MCP server is mounted, only that built-in ``read``
#   is named ``fs_read`` (``acp._dispatch.is_strands_side_read``), and every other
#   call is refused before the gate (``side_read_only_refusal``).
# * mimocode: its pre-approval surface is its own ``permission`` setting, and several
#   of its tools never ask (``memory``, ``history``, ``task``). The side session's seed
#   (``acp.harness.mimocode._mimocode_seed_denies``) denies every writer, the shell and
#   every unasked tool but ``invalid`` and ``mcp_tool_search``
#   (``acp.harness_tool_names.MIMOCODE_SIDE_DENIED_TOOLS``), which removes each from
#   the tool list the model is offered; the read-back refuses the session when one of
#   those denies is not in force or the harness mounts an MCP server of its own, the
#   array is empty, and the tripwire stops the harness on any other unasked call.
#   Captured on 0.1.15 (``test/fixtures/acp_frames/mimocode/side-read-only-live.jsonl``):
#   ``read``, ``grep`` and ``glob`` asked, no write or shell tool was offered and no
#   file was created. A read is proved only from the tool id the first ``tool_call``
#   frame states, for those three, with an absolute target
#   (``acp.harness_tool_names.MIMOCODE_READ_ONLY_BUILTINS``).
#
# Off this set (and on goose off POSIX) the side turn runs ``REJECT_ALL`` and its
# footer says tools are unavailable:
# * codex: no side session is measured to ask for every call it does not run as a
#   read.
# * opencode: its calls do ask, but through its own ``permission`` setting; it
#   reads no kiro agent spec, so the derived spec cannot express a read-only posture.
# * pi: Crew's gate extension asks about every call but expresses no read-only
#   posture.
ACP_BACKENDS_SIDE_READONLY = frozenset(
    {
        ACP_BACKEND_KIRO,
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_STRANDS,
        ACP_BACKEND_MIMOCODE,
    }
)

# Harnesses opted into the fail-closed approval posture: a ``tool_call`` frame carrying
# neither an ACP ``kind`` nor a classification under the harness's own ``_meta`` channel
# (an MCP server, or the harness's own shell -- a bare tool name does not count)
# classifies as nothing, and its approval is refused rather than answered blind.
#
# Membership needs a recording of every tool class, since a few frames show a channel
# exists but never that no class omits it. The coverage pin in
# ``test_acp_goose_backend.py`` asserts every committed ``tool_call`` frame in a member's
# corpus is classifiable.
#
# goose is in because its builtin shell frames carry no ``kind`` at all (captured live)
# and every recorded frame carries its channel. kiro-cli is out, as measured: its
# ``todo_list``, ``knowledge``, ``subagent`` and ``goal`` frames carry no ``kind`` and no
# MCP server (only ``_meta.kiro.toolName``), so the refusal would deny a ``knowledge`` or
# ``subagent`` approval on any session whose spec enables them. ``kas`` publishes
# ``_meta.kiro`` too and stays out until its corpus records every class. A harness
# outside the set keeps its behaviour exactly. Adding one is one entry here, and the pin
# then checks it against its own recordings.
#
# The channel TABLE lives in ``kiro_crew.acp._dispatch`` (wire field names are driver
# detail); its rows carry no membership, so this set alone is the scope.
ACP_BACKENDS_META_IDENTITY: FrozenSet[str] = frozenset({ACP_BACKEND_GOOSE})

# Backends whose ``session/request_permission`` names no ``kind`` and whose
# tool_call ``kind`` is SAFE to carry onto the permission event, so the gate's
# write-plane routing for ``edit``/``delete`` sees the harness's classification.
# Only write-plane kinds are carried (``_dispatch.build_permission_event`` withholds
# the rest); the read-only proof is never fed a carried kind. Membership decides
# whether ``AcpSessionHandle`` hands its ``tool_kind_cache`` to that builder; for a
# non-member the frame's own ``kind`` stands.
# KAS is the member: its permission ``toolCall`` is id, status and title only
# (``test/fixtures/acp_frames/kas/session.jsonl``), and it has ``delete_file``. Its
# per-built-in kinds (``test/fixtures/kas_builtin_tool_ids.json``,
# ``tool_call_kind``) include ``search`` on ``list_directory`` and ``other`` on
# ``code``/``tool_search``, which is why the carry stops at the write plane.
# kiro-cli is NOT a member although its permission frames omit ``kind`` too: its
# gates route edits by the diff content block, it has no delete tool, and a carried
# ``edit`` would change what its kindless governance classification sees (H13).
# claude-agent-acp, codex-acp and the rest are unmeasured, and a wrong kind on a
# permission event can only narrow or veto.
ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL: FrozenSet[str] = frozenset({ACP_BACKEND_KAS})

# Backends whose ``tool_call`` frame says, in a field the harness writes, whether
# an MCP server served the call, so the session handle can give each non-shell
# call its own silence bound (``acp.tool_silence``): a built-in, an MCP tool on a
# network or a stdio server, or a sub-agent call. kiro-cli names the server in
# ``_meta.kiro.mcpServerName`` on an MCP call and stamps ``_meta.kiro.toolName``
# on every tool, built-ins included (``acp_frames/kiro/tool-classes-b-live.jsonl``,
# ``acp_frames/kiro/side-read-only-live.jsonl``); KAS names the server in
# ``_meta.kiro.serverName`` on an MCP call and stamps the tool's ACP ``kind`` on a
# built-in (``acp_frames/kas/mcp-live-apply-live.jsonl``,
# ``acp_frames/kas/side-read-only-live.jsonl``). A harness outside the set keeps
# the oracle-driven tool-stall rules alone: with no such field a quiet MCP call
# reads as a built-in and would get the built-in's five-minute bound.
ACP_BACKENDS_TOOL_SILENCE_TIMER: FrozenSet[str] = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KAS})

# Backends whose ACP stream reports a stubbed ``kirocrew-core`` ``spawn_sub_agents``
# call the way a relayed mark is confirmed (``kiro_crew.spawn_call_receipts``): the
# ``tool_call`` frame names the server and tool in ``_meta.kiro.mcpServerName`` and
# ``_meta.kiro.toolName``, and the terminal ``tool_call_update`` under the same
# ``toolCallId`` carries the MCP result text in ``rawOutput``
# (``acp_frames/kiro/spec-servers-off-wire-live.jsonl``). Only a member's parent holds
# a brokered reply's relayed mark. KAS is not a member: it names the server in
# ``_meta.kiro.serverName`` and its result frames were not checked. On any other
# harness a brokered reply's completions are delivered, as before.
ACP_BACKENDS_SPAWN_CALL_RECEIPTS: FrozenSet[str] = frozenset({ACP_BACKEND_KIRO})

# Backends whose sub-agent calls the direct ``AcpClient`` tells apart from the
# parent's (``acp.client_permissions._is_child_permission_frame``): a frame under a
# foreign ``sessionId`` (kiro-cli's sub-agents run in their own session), or a
# Claude tool call stamped ``_meta.claudeCode.parentToolUseId``. That fixture
# (``test/fixtures/claude_native_subagents/agent-task-0.94.0.jsonl``) records the
# stamp on ``session/update`` frames only; no ``session/request_permission`` frame
# carrying it has been recorded. For Claude, what keeps a child's call out today is
# the dashboard's ``_native_child_tc`` set, filled from those update frames and read
# by ``dashboard.chat_turn.tool_approval`` before any override is answered. Only on a
# member does "Trust all tools" answer a deny-rule override card with no card
# (``security.deny_waiver.child_calls_marked``): on any other backend a child's call
# would look like the parent's, so the card goes to a person. KAS is not a
# member because the direct client does not serve it; the shared runtime's set
# below covers KAS.
ACP_BACKENDS_DIRECT_CLIENT_CHILD_CALLS_MARKED: FrozenSet[str] = frozenset(
    {ACP_BACKEND_KIRO, ACP_BACKEND_CLAUDE}
)

# The same question for the shared runtime's ``AcpSessionHandle``
# (``acp.session_handle_permissions._build_permission_event``): a frame under a
# foreign ``sessionId``, a native KAS sub-agent's call, told apart by the id its
# ``agentSubtaskId`` frame recorded, or a Claude child's call on the parent's
# session, told apart by its ``parentToolUseId`` stamp, as the direct client reads it.
ACP_BACKENDS_SHARED_RUNTIME_CHILD_CALLS_MARKED: FrozenSet[str] = frozenset(
    {ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE}
)

# Backends whose child may ask THIS host for an access token over the
# ``_kiro/auth/getAccessToken`` connection-level request, to be answered from Kiro
# Crew's own credential vault (:mod:`kiro_crew.auth`). KAS is the member: when Crew
# holds a signed-in identity of its own it spawns the relay WITHOUT
# ``--auth-method cli`` (see :func:`kiro_crew.acp.kas_transport.build_kas_argv`),
# which leaves the engine's credential callback on the wire for Crew to answer.
# Membership is what authorizes handing a child a credential at all; that method
# from a non-member is answered method-not-found, never with a token (positive
# membership, harness-parity H5). Distinct from
# ``host_auth.backends_retired_by_host_logout()``: "may be handed Crew's credential"
# and "is invalidated by a kiro-cli logout" are different properties, and a member
# spawned in cli-owned mode never receives the callback.
# opencode (``opencode-login``) and pi (``pi_terminal_login``, ``auth.json``) are
# not members: each authenticates from its own credential store and advertises its
# own auth method. deepseek is not either: it advertises ``authMethods: []`` and
# resolves its provider key inside the harness.
# Captured live on KAS 0.66.70 (kiro-cli 2.35.1 spawned WITHOUT ``--auth-method
# cli``): ``test/fixtures/acp_frames/kas/host-auth-callback-live.jsonl``. The
# request has empty params; the answer is client-to-agent, off the capture.
ACP_BACKENDS_HOST_AUTH_CALLBACK = frozenset({ACP_BACKEND_KAS})

#: Backends whose engine sends an MCP OAuth consent URL to its client as a
#: ``_kiro/openExternalUrl`` request, after the client starts a sign-in with
#: ``_kiro/mcp/resetServer``. Membership makes the handshake-declared channel
#: live: the reader loop answers that request and the session starts sign-ins.
#: KAS is the only member; it declares ``openExternalUrl`` in
#: ``KAS_CLIENT_CAPABILITIES``. KAS 0.66.70 (kiro-cli 2.36.0) live: after
#: ``_kiro/mcp/resetServer`` with ``startOAuth`` on an OAuth-gated http server, the
#: engine sent the consent URL as ``_kiro/openExternalUrl`` {url}
#: (acp_frames/kas/open-external-url-live.jsonl).
#: kiro-cli is not a member: its engine runs the OAuth flow itself and reports the
#: URL as ``_kiro.dev/mcp/oauth_request``.
#: claude, codex, opencode, pi, goose and deepseek are not members: none of them
#: defines either method.
ACP_BACKENDS_OPEN_EXTERNAL_URL = frozenset({ACP_BACKEND_KAS})

#: Backends whose agent asks its CLIENT for the hooks matching a trigger, and to
#: run one, over ``_kiro/hooks/list``, ``_kiro/hooks/sessionStart`` and
#: ``_kiro/hooks/executeHook``. Only KAS defines that channel, and the answers
#: carry -- and the last one runs -- operator-authored hook commands, so the route
#: that serves them is gated on membership rather than on the method name alone:
#: the dispatch loop it lives in is shared by every backend served by the shared
#: runtime, and a non-member sending any of them is answered ``-32601`` like any
#: other method it does not serve.
#:
#: Membership authorizes the ROUTE only. The handshake does not announce the
#: channel (``KAS_CLIENT_CAPABILITIES``), so a member asks nothing yet.
#:
#: kiro-cli is not a member: it runs the spec's hooks itself
#: (see ``ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS``, which excludes it) and sends no
#: ``_kiro/hooks/*`` request.
ACP_BACKENDS_HOOKS_LIST = frozenset({ACP_BACKEND_KAS})

#: Backends that bring their OWN workflow engine, reached over the
#: ``_kiro/workflow/*`` extension methods (:mod:`kiro_crew.kas_workflows`). For a
#: member, the harness owns workflow definitions ("recipes"), orchestration and
#: run history, and Crew drives and mirrors it instead of running its own
#: ``ctx``-script engine. Every other backend keeps Crew's engine unchanged.
#:
#: KAS serves the methods on every connection, whatever the session's workflows
#: setting says. That setting only gates the model-facing tools. Membership
#: authorizes the route, and the operator's ``agent.kas_workflows`` opt-in
#: (:func:`kiro_crew.kas_workflows.engine.kas_workflows_enabled`) decides whether
#: Crew uses it, because the KAS surface is still pre-release.
#:
#: kiro-cli is not a member: it serves no ``_kiro/workflow/*`` method, so a
#: kiro-cli chat keeps Crew's own engine.
#:
#: KAS's membership is captured live in
#: ``test/fixtures/acp_frames/kas/workflow-run-live.jsonl``: the advertised ``extensionMethods``, the
#: ``workflowsEnabled`` echo, a workspace recipe listed, created and invoked, the
#: ``run_start`` .. ``run_complete`` lifecycle, step notes on ``_kiro/session/notify``,
#: a step parked for input and answered on its own session, and load / inspect /
#: list. ``test/test_kas_workflows_live_capture.py`` folds it through the mirror.
ACP_BACKENDS_NATIVE_WORKFLOWS = frozenset({ACP_BACKEND_KAS})

#: Backends whose session never runs the agent spec's own ``hooks``, so Crew's turn
#: loop fires them instead
#: (:mod:`kiro_crew.agent_sdk.spec_hooks`). KAS takes its agent over
#: the wire and the ``customAgents`` schema has no slot for them
#: (``acp.kas_agents.UNSUPPORTED_SPEC_KEYS``). kiro-cli is NOT a member and must
#: never become one: it reads the spec off disk and runs the field itself, so
#: membership there would run every spec hook twice. A harness added later stays
#: out until it is shown to drop the field.
#:
#: goose and opencode are members: their session/new element set has no hooks
#: field either, and both send a permission request for every tool call (goose
#: under the ``approve`` mode Crew seeds and reads back, opencode under the
#: ``ask`` permission Crew seeds and reads back), which is where the turn loop runs
#: a PreToolUse hook. Their tool matchers meet the harness's own tool names
#: through :mod:`kiro_crew.acp.harness_tool_names`. claude and codex are NOT: each
#: approves some calls inside the harness without asking, so a PreToolUse hook
#: would be skipped on exactly those calls until Crew makes them ask.
#:
#: strands is a member: the CLI has no Kiro hook runner, and Crew's gate module
#: makes every Strands tool call ask (``Routing.VERIFIED_GATE_EXTENSION``). Its
#: matchers meet the Strands built-in names through
#: :data:`kiro_crew.acp.harness_tool_names.STRANDS_TOOL_IDS_BY_KIRO_TOOL`, for a
#: call the gate proved is that built-in only.
#:
#: mimocode is NOT a member, although it asks under the same seed opencode does: several
#: of its own tools never reach its permission service at all (``memory``,
#: ``history``, ``task``, and an edit under its memory directory; ``cron`` too,
#: which the launch pins off), so a PreToolUse hook would be skipped on exactly
#: those calls, the claude and codex ground.
#:
#: antigravity is NOT a member, on the same ground: under the ``default`` mode Crew
#: writes, Antigravity ACP 1.4.4 runs its file reads with no permission request
#: (``test/fixtures/acp_frames/antigravity/turn-live-tools.jsonl``), so a PreToolUse
#: hook would be skipped on every read.
ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS = frozenset(
    {ACP_BACKEND_KAS, ACP_BACKEND_GOOSE, ACP_BACKEND_OPENCODE, ACP_BACKEND_STRANDS}
)

#: Backends whose session never runs the agent spec's own ``hooks``, so Crew's turn
#: loop fires the events that cannot refuse a tool call: ``postToolUse``,
#: ``userPromptSubmit``, ``agentSpawn`` and ``stop``. Every member of
#: ``ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS`` is one, since Crew fires all five there.
#:
#: claude and codex are members of this set alone. Neither harness is handed the
#: spec, so nothing else runs the field, and none of these four events needs a
#: permission request to fire on. ``preToolUse`` does, and each approves some calls
#: inside the harness without asking: claude its pre-approved tools, codex every
#: read and every command that stays inside its own sandbox under the ``read-only``
#: mode Crew sets (the live codex captures needed a command asking to leave that
#: sandbox to raise a request at all). A gating hook would be skipped on exactly
#: those, so their ``preToolUse`` entries keep the session-start notice that says
#: they do not run. That is why both stay out of the gating set, whose every branch
#: (the unreadable-spec block, the permission-request gate, the skipped
#: informational fire) assumes each covered call reaches Crew as a permission
#: request.
#:
#: codex runs hooks of its own, but reads them from its own config layers
#: (``~/.codex/hooks.json``, ``[hooks]`` in ``config.toml``), never from the Kiro
#: spec, and codex-acp's ``session/new`` has no hooks field, so Crew firing the
#: spec's hooks runs none of them twice.
#:
#: antigravity is a member of this set alone for the same reason: it is handed no
#: spec, and its file reads run with no permission request, so its ``preToolUse``
#: entries get the same notice.
#: mimocode is a member on the same ground. ``mimo acp`` is handed no spec and its
#: ``session/new`` has no hooks field, so nothing else runs the field. It stays out
#: of the gating set because some of its tools never reach its permission service
#: (``memory``, ``history``, ``task``, an edit under its memory directory, and
#: ``question`` and ``plan_exit``, which ask through its question service), so a
#: gating ``preToolUse`` hook would be skipped on exactly those calls. Every call,
#: asked or not, is named through ``MIMOCODE_TOOL_IDS_BY_KIRO_TOOL`` from its
#: ``tool_call`` title (``start_event_tool_id``), so an ``actor`` ``status`` that
#: never asks still meets a ``use_subagent`` matcher.
#:
#: kiro-cli is NOT a member and must never become one: it runs the field itself,
#: so membership would run every spec hook twice.
ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS = ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS | frozenset(
    {ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_MIMOCODE}
)

#: Backends on the direct ``AcpClient`` whose session never reads the agent spec's
#: ``toolsSettings`` shell and write allowlists, so Crew's gate enforces them: the
#: client reads ``shell.denyByDefault``/``allowedCommands`` and
#: ``fs_write.fallbackAction: "deny"``/``allowedPaths`` from the spec it projects
#: (``acp.spec_tools_allowlists``), stamps them on the session's own permission
#: requests, and the gate's ``spec-shell-allowlist`` and ``spec-write-allowlist``
#: rows refuse what they do not cover, ``AUTO_APPROVE`` included. KAS gets the same
#: stamps from the shared runtime's session handle, so it is not a member here.
#:
#: claude is a member. Its settings seed adds ``permissions.ask`` rules for the
#: shell and the file-write tools while either allowlist is set, so a call the
#: harness would approve on its own (a read-only command, an edit under
#: ``acceptEdits``) still raises the request the gate answers.
#:
#: opencode is a member. Its seed (``ACP_BACKEND_PERMISSION_SETTING``) puts
#: ``"*": "ask"`` last in its resolved ``permission`` rules, which the read-back
#: confirms before the session starts, and denies its ``task`` sub-agent. Measured
#: on 1.18.30: every ``bash``, ``write`` and ``edit`` call then sent
#: ``session/request_permission``, a project config allowing ``bash`` and ``edit``
#: included. Its own allow-always would stop it asking, so the client answers it
#: once only (``client_permissions.approve_tool``).
#:
#: goose is a member. Its seed is ``GOOSE_MODE=approve``, and every chat session
#: runs on a goose home Crew builds for the spawn
#: (``acp.harness.goose.build_session_goose_root``): no ``permission.yaml``, so no
#: ``user.always_allow`` entry skips the request, and ``summon`` (``delegate``,
#: whose sub-agent's calls name no tool) and ``extensionmanager`` switched off.
#: Measured on goose 1.61.1 on that home, with the user's ``permission.yaml``
#: allowing ``shell`` and ``write``: every ``shell`` and ``write`` call sent
#: ``session/request_permission``. A session restored from before still carries
#: ``delegate``; its own request names the ``summon`` extension, which the client
#: refuses as a server it never placed. goose's allow-always would stop it asking
#: for the rest of the process, so the client answers it once only. Windows hosts
#: refuse a goose chat session, since no such home is built there.
#:
#: kiro-cli is NOT a member and must never become one: it reads ``toolsSettings``
#: off disk and enforces it itself, and Crew's narrower pattern subset would refuse
#: commands kiro-cli allows. The other backends stay out until their seed is shown
#: to make every shell and write call ask.
ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS: FrozenSet[str] = frozenset(
    {ACP_BACKEND_CLAUDE, ACP_BACKEND_GOOSE, ACP_BACKEND_OPENCODE}
)

#: Backends whose session never reads the agent spec's ``resources``, so Crew puts
#: the steering documents its ``file://`` entries name into the prompt, with the
#: global and project ``.kiro/steering`` trees kiro-cli adds to them
#: (``context_assembly.inclusion.steering_resources_part``). Crew sends them at
#: session start and again after a compaction, for the Kiro Crew default agent in a
#: chat that is not a crew member's. Context assembly asks it by provider label
#: (``agent_sdk.drivers.acp.crew_loads_spec_steering``).
#:
#: claude, codex, opencode, pi, antigravity and mimocode are the members: each is
#: handed no spec, reads no ``.kiro/steering`` tree of its own, and Crew's prompt text
#: reaches each one. For mimocode that was measured on 0.1.15: in a project holding both a
#: ``.kiro/steering`` rule and an ``AGENTS.md`` it answered from ``AGENTS.md`` and
#: said it had not been told the steering rule. kiro-cli is NOT a member and must
#: never become one: it reads the spec off disk, so membership would send every
#: document twice. KAS is not either: it reports ``native_steering`` and loads the
#: trees itself. The other harnesses stay out until their prompt is shown to carry
#: the documents.
ACP_BACKENDS_CREW_LOADS_SPEC_STEERING: FrozenSet[str] = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_ANTIGRAVITY,
        ACP_BACKEND_MIMOCODE,
    }
)

#: Backends that read the project's ``AGENTS.md`` themselves from the session's
#: working directory, so Crew's steering load leaves that file out
#: (``agent_sdk.drivers.acp.reads_project_agents_md``). Crew sends the project as
#: the ACP ``cwd``. codex is a member: its project-doc discovery reads ``AGENTS.md``
#: from it. opencode and pi are members: each loads ``AGENTS.md`` from its working
#: directory and the folders above it into its system prompt. antigravity is NOT
#: a member: Antigravity ACP 1.4.4 does not read ``AGENTS.md`` from the session
#: ``cwd`` (measured live): with ``AGENTS.md`` in the
#: session ``cwd`` the model received no ``AGENTS.md`` content, so Crew's load
#: keeps delivering it there. claude is not: it reads the file only through a
#: project ``CLAUDE.md`` that imports or links to it, and only when its session loads
#: the project's memory files, so the load leaves it out there per session
#: (``context_assembly.agent_spec.harness_reads_agents_md``), not by label.
#: mimocode is not either, and is decided per session the same way: its instruction
#: loader looks ``AGENTS.md`` up from the session directory to the worktree root
#: (0.1.15, and in the run above the model quoted that file without calling a tool),
#: but an operator's ``MIMOCODE_DISABLE_PROJECT_CONFIG`` stops that lookup, and on a
#: folder Crew does not hold the flag reaches the child as it arrived
#: (``project_config_gate.mimocode_reads_project_agents_md``).
ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD: FrozenSet[str] = frozenset(
    {ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_PI}
)


# ── How a harness is made to ask ──
# Kiro Crew's PreToolUse gate -- the bundled denied-command rules, the
# sensitive-path block, the governance ceiling -- runs from exactly ONE place,
# ``HookManager.on_tool_call``, reached only from the permission-request branch of
# the dispatch parser. A harness that does not send ``session/request_permission``
# per tool call is a harness where none of those controls execute. So "how is this
# one made to ask?" is a security property, not a compatibility note, and it is
# named here rather than assumed at each call site.


class Routing(str, Enum):
    """The mechanism that makes a harness ask before it runs a tool.

    ``AGENT_SPEC`` -- the spawn names an agent, so the harness asks by
    construction and there is nothing to probe or apply.

    ``SESSION_CONFIG`` -- the ACP v1 session advertises a config option whose
    enforced value makes privileged tools ask. Kiro Crew verifies the option is
    advertised and applies it before the first prompt.

    ``SEEDED_SETTINGS`` -- the harness is made to ask by a settings file Kiro
    Crew writes, so reading back what was written would confirm it. **Declared but
    not enforced by this core**, because that read-back does not exist.
    ``AcpClient._write_claude_local_settings`` seeds ``permissions.defaultMode`` only
    into a file Crew owns and otherwise leaves the path alone. Only the STARTING mode
    is read back, and not on every session (``AcpClient._pin_claude_starting_mode``
    names which). Nothing is stripped and an inherited ``permissions.allow`` is never
    read back, so the guarantee cannot be asserted. A known gap, not a ``ROUTED`` this
    core cannot earn -- see ``docs/system-specs/modules/harness-onboarding.md``.

    ``VERIFIED_SEEDED_SETTINGS`` -- the harness is made to ask by a setting Kiro
    Crew supplies at session start, AND the harness's OWN RESOLVED configuration is
    read back before the first prompt, so a value its own config already carried, or
    a seed that did not take effect, is observed. When the read-back cannot confirm
    the required value the verdict is INDETERMINATE and the session is refused.
    Where the setting travels is the driver's business; it need not be a file (an
    environment value the harness resolves above its project config writes nothing
    into the repository).

    ``VERIFIED_GATE_EXTENSION`` -- the harness has NO gate of its own, so Kiro Crew
    loads one INTO it at spawn: an extension that intercepts every tool call and
    raises a confirm the adapter forwards as ``session/request_permission``. Before
    the first prompt a read-back (see :class:`Readback`) must show Crew's
    extension loaded from Crew's file; otherwise the session is refused. This
    proves the precondition, not the per-call emission; the frame corpus carries
    that.

    The extension is Crew's code running inside a third-party process with its
    permissions, a trust boundary: the file is read-only package data, named by
    absolute path, and nothing the agent says can change which file is named.

    ``UNVERIFIED`` -- Kiro Crew has NOT established how, or whether, this harness
    can be made to ask. This member exists so "we do not know" is a state a
    caller must handle rather than an absent case that falls through to a
    permissive branch. It always resolves INDETERMINATE, which refuses.
    """

    AGENT_SPEC = "agent_spec"
    SESSION_CONFIG = "session_config"
    SEEDED_SETTINGS = "seeded_settings"
    VERIFIED_SEEDED_SETTINGS = "verified_seeded_settings"
    VERIFIED_GATE_EXTENSION = "verified_gate_extension"
    UNVERIFIED = "unverified"


#: Harness id -> its routing mechanism.
#:
#: A ``.get(backend, Routing.UNVERIFIED)`` read is deliberate: an id this table
#: does not name fails closed rather than inheriting a neighbour's mechanism.
ACP_BACKEND_ROUTING: dict = {
    ACP_BACKEND_KIRO: Routing.AGENT_SPEC,
    ACP_BACKEND_KAS: Routing.AGENT_SPEC,
    # Declared, not enforced: only the starting mode is read back
    # (``_pin_claude_starting_mode``), never the rest of the seeded settings, and
    # ``SEEDED_SETTINGS`` is outside ``tool_gate.ENFORCED_ROUTINGS``, so a claude
    # session is not refused for it.
    ACP_BACKEND_CLAUDE: Routing.SEEDED_SETTINGS,
    ACP_BACKEND_CODEX: Routing.SESSION_CONFIG,
    ACP_BACKEND_OPENCODE: Routing.VERIFIED_SEEDED_SETTINGS,
    ACP_BACKEND_PI: Routing.VERIFIED_GATE_EXTENSION,
    ACP_BACKEND_GOOSE: Routing.VERIFIED_SEEDED_SETTINGS,
    # deepseek reaches the same member as pi, and by the same reasoning: the harness
    # has no gate of its own that decides a TOOL CALL, so Crew loads one into it.
    # Its sandbox permits an in-policy
    # action silently, DENIES an out-of-policy one with the denial in the tool
    # result, and its own ``session/request_permission`` carries only a
    # MODEL-INITIATED ask to escalate past that sandbox, so its approval POLICY is
    # real, readable, and routes nothing. That is why it is not
    # ``VERIFIED_SEEDED_SETTINGS``. What it does answer is its own
    # ``tools/pre-execute`` waterfall: a plugin returning ``{kind: 'ask'}`` makes its
    # tools core resolve the call through ``ctx.approval``, which its ACP bridge
    # answers by emitting ``session/request_permission`` per call. So the gate is an
    # extension Crew composes, which is this member, and the frame corpus carries the
    # live capture (``test/fixtures/acp_frames/deepseek/permission-request-live``).
    ACP_BACKEND_DEEPSEEK: Routing.VERIFIED_GATE_EXTENSION,
    # Copilot CLI asks per tool call unless its own allow-all is on, and it states
    # that switch as an ACP v1 session config option (``allow_all``) on every
    # session/new and session/load -- Codex's mechanism, applied the same way.
    ACP_BACKEND_COPILOT: Routing.SESSION_CONFIG,
    # The Strands CLI's Python-project ACP mode forwards a Strands interrupt as
    # ``session/request_permission`` and raises none for a tool call itself, so Crew
    # loads the project through its own gate module, which raises one per call --
    # pi's and deepseek's member. Live capture:
    # ``test/fixtures/acp_frames/strands/permission-deny-allow-live.jsonl``.
    ACP_BACKEND_STRANDS: Routing.VERIFIED_GATE_EXTENSION,
    # opencode's mechanism under MiMo Code's own variable: ``permission: "ask"`` in
    # ``MIMOCODE_CONFIG_CONTENT``, read back from ``mimo debug config`` before the
    # session spawns. Measured on 0.1.15: every shell and MCP call then sends
    # ``session/request_permission`` (``test/fixtures/acp_frames/mimocode``).
    ACP_BACKEND_MIMOCODE: Routing.VERIFIED_SEEDED_SETTINGS,
    ACP_BACKEND_ANTIGRAVITY: Routing.SESSION_CONFIG,
}


#: Harness id -> the ``(option_id, required_value)`` its SESSION_CONFIG routing
#: needs, as advertised by ``session/new`` and applied through
#: ``session/set_config_option``.
#:
#: codex-acp's default ``agent`` mode permits writes inside the workspace without
#: asking. Its ACP v1 ``mode`` selector is the enforceable boundary: ``read-only``
#: still permits passive READS -- ACP v1 has no way to require a prompt for those
#: -- but commands and changes request approval. That residual read gap does not
#: close and this option cannot close it; what makes it survivable is the
#: OS-boundary mask in ``acp_tool_gate.adapter_hidden_credential_dirs``, which
#: denies the child everything on the read-gate floor except the harness's own
#: token store.
ACP_BACKEND_PERMISSION_CONFIG: dict = {
    ACP_BACKEND_CODEX: ("mode", "read-only"),
    # Copilot CLI's ``allow_all`` option: ``off`` is "Require approval for tool,
    # path, and URL requests", its own default -- but a user default (the
    # ``COPILOT_ALLOW_ALL`` environment variable, ``--allow-all`` in a wrapper, a
    # restored session left on) can turn it on, so Crew writes ``off`` rather than
    # trusting the default. Measured on Copilot CLI 1.0.100. Passive reads inside
    # the session's directory run without asking, which is the same residual Codex
    # has and the same OS credential mask compensates for.
    ACP_BACKEND_COPILOT: ("allow_all", "off"),
    ACP_BACKEND_ANTIGRAVITY: ("mode", "default"),
}


#: Harness id -> the ``(option_id, value)`` written INSTEAD of the
#: :data:`ACP_BACKEND_PERMISSION_CONFIG` value when ``session/new`` advertises it.
#: The required value stays the floor: an adapter that does not offer the preferred
#: one keeps it, so an older adapter still runs as it did before.
#:
#: Codex's ``read-only`` mode makes Codex build its own OS sandbox (bubblewrap,
#: Seatbelt) inside Crew's, which Crew's seccomp filter and macOS both refuse, so
#: no command runs inside Codex's own sandbox; one runs only when Codex asks to
#: leave that sandbox and Crew's gate approves the ask, still inside Crew's wrap.
#: ``external-sandbox`` (codex-acp 2.17.0 and later, offered only when the harness sets
#: ``CODEX_ACP_EXTERNAL_SANDBOX=true``) runs commands inside Crew's wrap with
#: Codex's ``untrusted`` approvals, so commands and patches ask first, plain reads
#: included, unless a rule saved in Codex allows them. The harness offers it only with Codex's terminal sessions off, because
#: text typed into one would not ask.
#: ``resolve_spawn_masks`` refuses every unwrapped tier, so the host sandbox this
#: mode relies on is always there. Crew writes it only while the operator turned
#: ``agent.codex_external_sandbox`` on (:func:`codex_external_sandbox_enabled`); an
#: offer alone changes nothing.
ACP_BACKEND_PREFERRED_PERMISSION_CONFIG: dict = {
    ACP_BACKEND_CODEX: ("mode", "external-sandbox"),
}


#: Harness id -> the ``(setting_key, required_value)`` its
#: ``VERIFIED_SEEDED_SETTINGS`` routing needs in the configuration Crew supplies at
#: session start and then reads back out of the harness.
#:
#: OpenCode asks per tool call only while its ``permission`` setting is ``ask``. Its
#: own default is permissive, so a session that supplied nothing would never ask and
#: the PreToolUse gate would run for nothing -- which is why the required value is
#: data here rather than a literal at the seeding site: the same pair names what is
#: supplied, what is read back, and what the refusal reports.
# goose asks per tool call only in its ``approve`` mode, and its own default is
# ``auto``, which auto-approves -- so the same reasoning puts the required value here
# as data. The KEY is an environment variable rather than a config field because that
# is where goose resolves this setting from, and it resolves it ABOVE its own config
# file: an operator's ``GOOSE_MODE: auto`` cannot defeat the seed, and the resulting
# mode is reported in the ``session/new`` result itself.
#: deepseek has no entry, and it is the case that shows why membership here is not
#: the same question as "does this harness have a permission setting". It has one,
#: Crew can pin it, and a read-back can confirm it -- and it would still be a setting
#: about model-initiated escalations rather than about tool calls, so naming it here
#: would produce a ROUTED verdict for a harness that never asks. Its routing is
#: ``UNVERIFIED`` instead.
ACP_BACKEND_PERMISSION_SETTING: dict = {
    ACP_BACKEND_OPENCODE: ("permission", "ask"),
    ACP_BACKEND_MIMOCODE: ("permission", "ask"),
    ACP_BACKEND_GOOSE: ("GOOSE_MODE", "approve"),
}


#: Harness id -> the probe command its ``VERIFIED_GATE_EXTENSION`` routing reads
#: back out of the harness's command registry before the first prompt.
#:
#: The name is data here for the same reason the seeded setting is: it is what the
#: extension registers, what the read-back looks for, and what the refusal names,
#: and three sites spelling it independently would drift. The extension file itself
#: is package data resolved by the driver, not by this leaf.
ACP_BACKEND_GATE_PROBE_COMMAND: dict = {
    ACP_BACKEND_PI: "kiro-crew-gate",
    # deepseek's token is a PLUGIN name rather than a command name, because its
    # composition has no command registry to register into -- see
    # ``ACP_BACKEND_GATE_READBACK`` below for which read-back looks for it.
    ACP_BACKEND_DEEPSEEK: "kiro-crew-tool-gate",
    # The gate MODULE's own name: like deepseek's, a composition with no command
    # registry, so the gate reports itself through a load marker.
    ACP_BACKEND_STRANDS: "kiro-crew-strands-gate",
}


class Readback(str, Enum):
    """HOW a ``VERIFIED_GATE_EXTENSION`` harness is asked whether the gate loaded.

    The mechanism is one member of :class:`Routing` because the GUARANTEE is one
    thing -- Kiro Crew's own gate, loaded into a harness that has none, confirmed
    present before the first prompt -- but the QUESTION has to be asked in the
    harness's own terms, and two harnesses do not answer the same way. This enum
    is that difference, kept as data beside the routing table so a third harness
    is a row rather than a branch in the verdict.

    ``COMMAND_REGISTRY`` -- ask the harness. The extension registers a command and
    the harness's own registry reports it with the file it was loaded from, so the
    WITNESS is the harness: Crew reads back an answer it did not author. This is
    the stronger of the two and is preferred wherever a harness offers it.

    ``LOAD_MARKER`` -- ask Crew's own code, because the harness offers nothing to
    ask. The plugin writes one file at a path Crew names in the child's
    environment, carrying the probe name, the per-session nonce Crew issued, and
    its own resolved module URL. Present-with-this-nonce-and-this-module proves
    the plugin Crew shipped was composed, from Crew's file, in THIS session --
    which is the precondition. It is weaker than the member above in one specific
    way, stated rather than glossed: the witness is the gate itself, so it
    attests that Crew's code ran and not that the harness reports it running. A
    harness whose ACP surface adds no method, capability or ``_meta`` field -- which
    is the dsh ACP profile's own declared invariant -- leaves no third option, and
    a marker that is merely ABSENT refuses the session, so the failure direction
    is closed either way.
    """

    COMMAND_REGISTRY = "command_registry"
    LOAD_MARKER = "load_marker"


#: Harness id -> how its ``VERIFIED_GATE_EXTENSION`` read-back is performed.
#:
#: A ``.get(backend, Readback.COMMAND_REGISTRY)`` read would be wrong here: a
#: harness added to the routing table without a row would silently inherit a
#: read-back its driver never implements and report ROUTED for it. So the lookup
#: fails closed instead -- see :func:`gate_readback_for`.
ACP_BACKEND_GATE_READBACK: dict = {
    ACP_BACKEND_PI: Readback.COMMAND_REGISTRY,
    ACP_BACKEND_DEEPSEEK: Readback.LOAD_MARKER,
    ACP_BACKEND_STRANDS: Readback.LOAD_MARKER,
}


#: Harness id -> the slash commands Crew lets reach it as the start of a prompt.
#:
#: A member's prompt handler RUNS a prompt that begins with ``/<name>`` as its own
#: command instead of sending it to the model, and some of those commands move the
#: harness's permission state with no frame Crew can act on in time. Copilot CLI
#: 1.0.100 is the member, measured: a prompt of ``/allow-all on``, ``/yolo`` (an
#: alias its ``available_commands_update`` does not even list) or ``/permissions
#: allow-all`` turned its ``allow_all`` option on, and the ``config_option_update``
#: saying so arrived only on the NEXT config write, after tools would already have
#: run unasked. Its parser strips leading whitespace (space, tab, newline, NBSP,
#: ideographic space all measured), folds case (``/YOLO``), takes the token up to
#: the next whitespace as the name, and does NOT run a token carrying other
#: punctuation (``/yolo.``, ``/yolo/x``, ``//yolo``, ``/ yolo`` all reached the
#: model). A prompt, though, is text anyone upstream of the harness can author --
#: a channel message, a sub-agent task another model wrote, a cron body -- so the
#: command a prompt may start with is an ALLOWLIST: the ones that only read or
#: compact. ``/plan`` and ``/research`` are left out: plan mode ends in an offer to
#: continue in autopilot, which this build has not measured over ACP. Every other command-shaped first token is refused before the wire, so a
#: command this build has never seen fails closed rather than open. The
#: ``allow_all`` write at session start (``ACP_BACKEND_PERMISSION_CONFIG``) is the
#: other half: it is what undoes a value a restored session was left in.
ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST: dict = {
    # Antigravity's /plan and /usage are read-only session commands. /logout
    # clears the operator's credential, so a command-shaped prompt from a channel
    # or subagent must not reach it.
    ACP_BACKEND_ANTIGRAVITY: frozenset({"plan", "usage"}),
    ACP_BACKEND_COPILOT: frozenset(
        {
            "compact",
            "context",
            "env",
            "init",
            "list-dirs",
            "rename",
            "review",
            "security-review",
            "usage",
        }
    ),
}

#: Harness id -> the session modes that a SESSION_CONFIG member must never be seen in.
#:
#: The routing write proves the permission option's value when a session opens, and
#: the prompt allowlist keeps Crew's own prompts from moving it. Neither holds a
#: session there if the HARNESS moves itself, which is why a member here is watched
#: for the whole session (``AcpClient._tripwire_session_config``): a
#: ``config_option_update`` reporting the permission option off its required value,
#: or a ``current_mode_update`` naming one of these modes, stops the harness. For a
#: member whose permission option IS ``mode`` (Antigravity), a ``current_mode_update``
#: naming any mode other than the required one stops it, so this row is not what
#: decides there. Copilot
#: CLI 1.0.100's ``autopilot`` mode is described by the harness as one that "enables
#: allow-all and runs until task completion without user interaction", and a
#: ``mode`` write of it was measured turning ``allow_all`` on. Crew never writes a
#: mode to this harness, so seeing it means something other than Crew moved it.
ACP_BACKEND_FORBIDDEN_MODES: dict = {
    ACP_BACKEND_COPILOT: frozenset(
        {"https://agentclientprotocol.com/protocol/session-modes#autopilot"}
    ),
    ACP_BACKEND_ANTIGRAVITY: frozenset({"auto_edit", "yolo"}),
}


def session_config_drift_issue(backend: str, update: object) -> str:
    """Why a ``session/update`` *update* shows *backend* leaving its routed state, or ``""``.

    Pure. A backend with no :data:`ACP_BACKEND_FORBIDDEN_MODES` row is never refused,
    so this reads nothing for a harness outside the table (harness-parity H13).
    """
    forbidden = ACP_BACKEND_FORBIDDEN_MODES.get(backend)
    if forbidden is None or not isinstance(update, dict):
        return ""
    kind = update.get("sessionUpdate")
    option_id, required = ACP_BACKEND_PERMISSION_CONFIG.get(backend, ("", ""))
    if kind == "current_mode_update":
        mode = update.get("currentModeId")
        if option_id == "mode":
            # The routed value IS a session mode, so every other mode id is drift: an
            # allowlist of one. A list of the modes known to approve tools would pass a
            # mode a later release adds or renames (the agy CLI calls its auto-approve
            # modes ``accept-edits`` and ``auto``).
            if mode != required:
                return (
                    f"the harness switched itself to mode {mode!r}; "
                    f"Kiro Crew requires {required!r}"
                )
            return ""
        if isinstance(mode, str) and mode in forbidden:
            return f"the harness switched itself to mode {mode!r}, which approves tools on its own"
        return ""
    if kind != "config_option_update":
        return ""
    options = update.get("configOptions")
    if not option_id or not isinstance(options, list):
        return ""
    for option in options:
        if not isinstance(option, dict):
            continue
        if option.get("id") == option_id and option.get("currentValue") != required:
            return (
                f"the harness reported {option_id}={option.get('currentValue')!r} mid-session; "
                f"Kiro Crew requires {required!r}"
            )
        if option.get("category") == "mode" and option.get("currentValue") in forbidden:
            return (
                f"the harness reported mode {option.get('currentValue')!r} mid-session, "
                "which approves tools on its own"
            )
    return ""


#: The command-name grammar a member's parser runs: a word of letters, digits, ``-``
#: and ``_``. A first token outside it (a path such as ``/etc/hosts``, ``/yolo.``) is
#: not run as a command, so it is not refused either.
_PROMPT_COMMAND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
#: What may precede the slash and still leave a command for the harness to run. Its
#: parser strips Unicode whitespace; the zero-width format characters are stripped
#: here too although a measured ``\u200b/allow-all on`` did NOT run, because the
#: cost of reading one as a command is a refused prompt and the cost of the
#: opposite mistake is a gate turned off.
_PROMPT_LEADING_FILLER = re.compile(r"^[\s\u200b\u200c\u200d\u2060\ufeff]*")


def prompt_command_issue(backend: str, texts: Iterable[str]) -> str:
    """Why *backend* must not be sent a prompt made of *texts*, or ``""``.

    Pure and harness-neutral: it reads :data:`ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST`,
    so a backend without a row is never refused. Every text block is checked, not
    only the first, so the order a prompt builder lays blocks out in cannot decide
    which one the harness parses.
    """
    allowed = ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST.get(backend)
    if allowed is None:
        return ""
    for text in texts:
        if not isinstance(text, str):
            continue
        body = _PROMPT_LEADING_FILLER.sub("", text, count=1)
        if not body.startswith("/"):
            continue
        rest = body[1:]
        if not rest or rest[0].isspace():
            continue
        if not rest[0].isascii():
            # A character right after the slash that the two runtimes may not agree
            # on (``/\ufeffyolo``): the harness may strip it and run the command.
            return (
                f"'/' is followed by {rest[0]!r}, which the harness may strip before "
                f"reading a command name, so the prompt could run as the harness's own "
                f"command rather than reach the model. To send the text to the model, "
                f"start it without the slash."
            )
        # The name is read the way the harness reads it: the longest run of name
        # characters. What follows decides whether that run is a command. Nothing, or
        # whitespace -- U+FEFF included, which JavaScript's ``\s`` matches and
        # Python's ``split()`` does not -- ends a command name; an ASCII character
        # that is not whitespace (``/yolo.``, ``/etc/hosts``) makes it a path, never
        # run; any other character is one the two runtimes may disagree about, so the
        # prompt is refused rather than guessed at.
        match = _PROMPT_COMMAND_NAME.match(rest)
        if match is None:
            continue
        token = match.group(0)
        following = rest[match.end() : match.end() + 1]
        if following and not (following.isspace() or following == "\ufeff"):
            if following.isascii():
                continue
            return (
                f"'/{token}' is followed by {following!r}, a character the harness may "
                f"read as the end of a command name, so it could run as the harness's "
                f"own command rather than reach the model. Kiro Crew forwards only these "
                f"commands to it: {', '.join('/' + name for name in sorted(allowed))}. "
                f"To send the text to the model, start it without the slash."
            )
        if token.casefold() in allowed:
            continue
        return (
            f"'/{token}' would run as the harness's own command rather than reach the "
            f"model, and Kiro Crew forwards only these commands to it: "
            f"{', '.join('/' + name for name in sorted(allowed))}. Permissions are set "
            f"with Kiro Crew's own approval mode. To send the text to the model, "
            f"start it without the slash."
        )
    return ""


def routing_for(backend: str) -> "Routing":
    """The routing mechanism for *backend*, failing closed on an unknown id."""
    return ACP_BACKEND_ROUTING.get(backend, Routing.UNVERIFIED)


def permission_config_for(backend: str) -> tuple:
    """The ``(option_id, value)`` *backend* needs, or ``("", "")`` when it needs none."""
    return ACP_BACKEND_PERMISSION_CONFIG.get(backend, ("", ""))


def permission_value_for(backend: str, config_options: object) -> str:
    """The value to write for *backend*'s permission option, given ``session/new``'s options.

    The preferred value when the adapter advertises it (and, for codex, the operator
    turned ``agent.codex_external_sandbox`` on), otherwise the required one.
    """
    option_id, required = permission_config_for(backend)
    preferred_id, preferred = ACP_BACKEND_PREFERRED_PERMISSION_CONFIG.get(backend, ("", ""))
    if not preferred or preferred_id != option_id:
        return required
    if not offers_config_value(config_options, option_id, preferred):
        return required
    if backend == ACP_BACKEND_CODEX and not codex_external_sandbox_enabled():
        return required
    return preferred


def codex_external_sandbox_enabled() -> bool:
    """Whether ``agent.codex_external_sandbox`` is a JSON ``true``.

    Read from the gateway's last applied config when there is one, else from disk. Off
    when any part that can hold the setting was not read, since that part may say false:
    the load itself fills such a part with the defaults.
    """
    try:
        # Call-time: these pull in the config plane and ``cryptography``, which this leaf
        # stays off.
        from kiro_crew.auth.bridge import _read_whole
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.snapshot() or KiroCrewConfig.load()
        return cfg.agent.codex_external_sandbox is True and _read_whole(cfg)
    except Exception:  # noqa: BLE001 - an unreadable config keeps read-only
        return False


def offers_config_value(config_options: object, option_id: str, value: str) -> bool:
    """Whether ``session/new``'s *config_options* list *value* among *option_id*'s choices.

    Anything unreadable is False: the adapter is not known to offer it.
    """
    if not isinstance(config_options, list):
        return False
    for option in config_options:
        if not isinstance(option, dict) or option.get("id") != option_id:
            continue
        values = option.get("options")
        if isinstance(values, list) and any(
            isinstance(entry, dict) and entry.get("value") == value for entry in values
        ):
            return True
    return False


def config_option_value(config_options: object, option_id: str) -> str:
    """What a session's *config_options* say *option_id* is set to, ``""`` when they do not."""
    for option in config_options if isinstance(config_options, list) else ():
        if isinstance(option, dict) and option.get("id") == option_id:
            value = option.get("currentValue")
            return value if isinstance(value, str) else ""
    return ""


@dataclass(frozen=True)
class KnownLimitation:
    """A harness problem a newer adapter release fixes, as plain data.

    Read today by :func:`known_limitation_issue` for a new chat's notice; kept free
    of any surface so a Settings card row can read the same entries later.
    """

    #: Stable handle for tests and a later card row's label key.
    id: str
    #: The ``agent.acp_backend`` id this applies to.
    harness: str
    #: The condition: the session is affected while Kiro Crew does NOT write this
    #: ``(option_id, value)`` (:func:`permission_value_for`).
    missing_config_value: tuple[str, str]
    #: What goes wrong and what to avoid, in English like every other new-chat notice.
    #: :func:`_way_out` adds the step.
    message: str
    #: The setting that has to be on: its key, and its label in Settings.
    setting: tuple[str, str]
    #: The package the fix ships in.
    needs_adapter: str
    #: The first ``needs_adapter`` release with the fix; ``""`` while none exists.
    fixed_in: str


#: Every known limitation, in the order a chat shows them.
#:
#: codex: Crew writes ``mode=external-sandbox`` only when the adapter offers it and
#: ``agent.codex_external_sandbox`` is on (:func:`permission_value_for`); otherwise
#: the session keeps ``read-only``, whose own OS sandbox Crew's sandbox refuses, so
#: no command runs inside Codex's own sandbox; one runs only when Codex asks to
#: leave that sandbox and Crew's gate approves the ask, still inside Crew's wrap.
#: The condition is that same write, so the notice cannot disagree with what the
#: session writes.
KNOWN_LIMITATIONS: tuple[KnownLimitation, ...] = (
    KnownLimitation(
        id="codex_shell_in_crew_sandbox",
        harness=ACP_BACKEND_CODEX,
        missing_config_value=ACP_BACKEND_PREFERRED_PERMISSION_CONFIG[ACP_BACKEND_CODEX],
        message=(
            "Shell commands fail in this Codex chat until Codex asks to run them outside "
            "its own sandbox. Avoid Trust mode in Codex chats: a command that runs can read "
            "every file Codex reads, including ~/.codex/auth.json."
        ),
        setting=("agent.codex_external_sandbox", "Codex: use codex-acp's external-sandbox mode"),
        # ``ACP_BACKEND_NODE_ADAPTER_PACKAGES[codex]``, spelled out: this leaf may not
        # import ``backends_launch``; a test holds the two equal.
        needs_adapter="@agentclientprotocol/codex-acp",
        fixed_in="2.17.0",
    ),
)


def _way_out(entry: KnownLimitation, adapter_version: str) -> str:
    """The step that ends *entry*, naming only what this session lacks. ``""`` on Windows,
    where the harness never asks for the mode."""
    if sys.platform == "win32":
        return ""
    steps = []
    found, fixed = (re.match(r"(\d+)\.(\d+)\.(\d+)", v) for v in (adapter_version, entry.fixed_in))
    if found and fixed and tuple(map(int, found.groups())) < tuple(map(int, fixed.groups())):
        steps.append(
            f"update the codex-acp that kirocrew doctor shows to {entry.fixed_in} or later"
        )
    turned_on = codex_external_sandbox_enabled()
    if not turned_on:
        key, label = entry.setting
        steps.append(f'turn on "{label}" with: kirocrew config set {key} true')
    if not steps:
        return ' See "Codex replies in chat, but shell commands fail" in the troubleshooting guide.'
    # No full stop after the command, which a person may copy too.
    return f" For new chats, {', then '.join(steps)}{'.' if turned_on else ''}"


def known_limitation_issue(backend: str, config_options: object, adapter_version: str = "") -> str:
    """The notice for each :data:`KNOWN_LIMITATIONS` entry this session has, else ``""``.

    *config_options* is the session's ``session/new`` ``configOptions``. Silent
    while there are none (both drivers start from ``[]``), as the other new-chat
    notices are before the handshake: no options is no evidence of a missing offer.
    *adapter_version* is the release the session's adapter reported, ``""`` when unread.
    """
    if not isinstance(config_options, list) or not config_options:
        return ""
    entries = [entry for entry in KNOWN_LIMITATIONS if entry.harness == backend]
    if not entries:
        return ""
    written = (permission_config_for(backend)[0], permission_value_for(backend, config_options))
    return " ".join(
        entry.message + _way_out(entry, adapter_version)
        for entry in entries
        if entry.missing_config_value != written
    )


def permission_setting_for(backend: str) -> tuple:
    """The ``(setting_key, value)`` *backend* seeds, or ``("", "")`` when it seeds none."""
    return ACP_BACKEND_PERMISSION_SETTING.get(backend, ("", ""))


def gate_probe_command_for(backend: str) -> str:
    """The probe command *backend*'s gate extension registers, or ``""`` when none."""
    return ACP_BACKEND_GATE_PROBE_COMMAND.get(backend, "")


def gate_readback_for(backend: str) -> Readback | None:
    """How *backend*'s gate-extension read-back is performed, or ``None``.

    ``None`` means this harness declares no read-back style, and every caller
    treats that as a refusal rather than picking one: a harness routed through
    :data:`Routing.VERIFIED_GATE_EXTENSION` whose style is unknown would otherwise
    report ROUTED for a check its driver never runs.
    """
    return ACP_BACKEND_GATE_READBACK.get(backend)


# These classes keep the facade as their module: it is the path every caller
# imports them from, so a pickled or logged reference names that path.
Routing.__module__ = "kiro_crew.agent_sdk.backends"
Readback.__module__ = "kiro_crew.agent_sdk.backends"
