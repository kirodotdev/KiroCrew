---
title: Member mounts follow the stub set, so a Bot chat's kirocrew-dashboard and kirocrew-panel can reach the shared backend
summary: "Nothing built; it changes no code. Part of [#51099](https://github.com/kirodotdev/KiroCrew/issues/51099): proposes that a Bot chat's `kirocrew-dashboard` and `kirocrew-panel` mounts carry the session's broker stub when one new function (`member_mount_stub`) allows it, so they reach the shared backend instead of one full copy per Bot chat, after a Phase 0 pull request runs each call in its caller's lane."
status: draft
author: jingchaodev
created: 2026-12-30
last-audited: 2026-12-30
audited-at: a3c46479c30
doc-pr: null
implementation-prs: []
tracking-issues: [51099]
supersedes: []
superseded-by: []
---

# RFC: Member mounts follow the stub set

Status: draft. Nothing is built, and this document changes no code. Acceptance is
requested from a maintainer. It is part of
[#51099](https://github.com/kirodotdev/KiroCrew/issues/51099). Code was read at
`a3c46479c30` (main, 2026-12-30). It holds with or without
[#51107](https://github.com/kirodotdev/KiroCrew/pull/51107). It lands as its own pull
request before any code, because it moves two servers out of the per-session OS
sandbox (section 8), which [CONTRIBUTING.md](../../CONTRIBUTING.md) counts as a large
change.

## 1. Summary

A Bot's own chat (its DM thread, a member session) gets two of Kiro Crew's servers as
session-level mounts: `kirocrew-dashboard` (session control) and `kirocrew-panel` (the
Bot's panel and Dashboard page). The one writer of those mounts,
`_member_session_element` in `src/kiro_crew/members_parts/member_sessions.py`, always
builds a stdio element that launches the server directly. On an install that routes
Kiro Crew's servers (`kirocrew-core` in the stub set, which brings these two in as
followers), every other Kiro Crew server of that chat reaches one shared backend
through a broker stub. These two still start one full Python process each, in every
Bot chat.

This RFC proposes that a member mount follows the stub set. One new function,
`member_mount_stub`, decides it for each mount: the writer returns a broker stub that
carries this session's token only when every condition in 5.1 holds, and today's
element otherwise. The code pull request has two parts: (a) the rewriter writes stubs
for the mounted servers at gateway start, under an overlay key of their own, and (b)
the writer returns them. On every harness but KAS, the worker-tools mount for
`kirocrew-work` that [#60943](https://github.com/kirodotdev/KiroCrew/pull/60943) adds
uses the same writer, so it follows wherever the dashboard and panel mounts do. On KAS
it is a declaration in the projected spec and keeps today's launch (5.3). On pi none
of the three follows, because pi builds them before its declared stubs join the array
(5.3, open question 4). The `kirocrew-mate` mount keeps today's element (open
question 2).

A shared backend runs one call at a time for every chat it serves. So a pull request of
its own, Phase 0, lands before the code pull request. It runs each call of both servers
in its caller's lane, the shape
[#60945](https://github.com/kirodotdev/KiroCrew/pull/60945) proposes for
`kirocrew-work` (section 5.5).

## 2. Motivation

### 2.1 What one host shows

These numbers come from read-only `/proc` reads on one Linux x86_64 host on 2026-12-29.
The install there routes `kirocrew-core`. Each of its 9 Bot chats (agent
`kirocrew-mate-conductor`) ran 5 broker stubs, 17.6 MB of anonymous memory each, and
two full servers that the chat launched directly:

| Server | Copies | Anon memory each (p50) |
|---|---:|---:|
| `mcp-dashboard` | 9 | 76.0 MB |
| `mcp-panel` | 9 | 79.5 MB |
| Both | 18 | 1.40 GB in total |

With this RFC, where 5.1 holds for each of these chats, the two servers would run as 18
stubs and 2 shared backends. The estimate below takes the numbers above and assumes
that one shared backend is the size of one copy. The code pull request measures it
(section 6).

| These two servers | Today | With this RFC (estimate) |
|---|---:|---:|
| Full server processes | 18 | 2 |
| Stub processes | 0 | 18 |
| Anon memory | 1.40 GB | ~0.47 GB |

That is ~0.93 GB less at 9 Bot chats, or ~103 MB per Bot chat. The process count rises
by 2, and the count of full Python servers falls by 16. Under the same assumption, one
Bot chat on its own pays ~35 MB more (two stubs beside the two backends), so the saving
starts at the second Bot chat. This RFC claims processes and memory only, not seconds.

The saving reaches only installs that route `kirocrew-core` today. On a default install
`McpGatewayConfig.stub_servers` is empty and auto-share skips every `kirocrew-*` name
(`mcp_gateway/auto_share.candidates`). So no Kiro Crew server is routed there, and this
RFC saves nothing until something routes `kirocrew-core`: the operator (MCP Management
writes `mcp_gateway.stub_overrides`), #51107's Phase 1, or Phase 1 of the accepted
[rfc-python-rust-hybrid-backend.md](rfc-python-rust-hybrid-backend.md), which puts the
managed servers in the distribution roster.

### 2.2 Why, in the code

1. Both servers are `opt_in` in `agent._MANAGED_MCP_SERVERS`, so `build_agent_config`
   never emits them. The Bot chat's spec keeps only the emitted platform servers, plus
   `kirocrew-work` (`agent_materialization/service_agents._install_mate_conductor_agent`).
   Other specs declare one of the two servers. The team lead declares
   `kirocrew-dashboard` (`_mount_team_lead_dispatch`), and so do the conductor specs
   (`agent_materialization/conductor_agents._conductor_mcp_servers`, which
   `_conductor_spec`, `_install_pipeline_conductor_agent` and
   `_install_security_conductor_agent` use). The dashboard manager declares
   `kirocrew-panel` (`_install_dashboard_manager_agent`). Those declared copies already
   follow the stub set.
2. The stub set wraps only what a spec declares: "Joining the stub set mounts nothing"
   (`docs/architecture/mcp.md`, "Managed servers that follow kirocrew-core"). A session
   gets its stubs from its agent's overlay (`mcp_gateway/session_servers.pooled_session_servers`),
   and gatewayd starts a backend only for a `KIROCREW_MCP_TARGET_<SERVER>` target that
   the rewriter wrote. So a Bot chat's agent overlay holds no stub for these two
   servers today.
3. The member mount is the only way a Bot chat gets them (`member_panel_session_server`).
   Its element carries the session's identity in its launch env (`STUB_SESSION_TOKEN_ENV`,
   `KIROCREW_SESSION_KEY`, `KIROCREW_BOUND_PORT`), and each call site drops any
   same-named entry before it appends the element. The chat's harness starts the server
   as its own child, so each Bot chat runs its own copy.

The `kirocrew-work` element that #60943 adds to a conductor-created chat whose agent
does not mount that server is a session-level element from the same writer, on every
harness but KAS.

### 2.3 Why #51107 does not cover it

[#51107](https://github.com/kirodotdev/KiroCrew/pull/51107) proposes to route
`kirocrew-core` by default (its change to `_resolve_stub_base`). Its own table counts
`mcp-dashboard` and `mcp-panel` at 2 copies each, and its goal is "one backend per
launch identity for the whole machine, whatever the number of chats". Its change
reaches only servers a spec declares (point 2 above). So after it lands, a Bot chat
still starts both servers itself, and that goal stays false for Bot chats. This RFC
adds the missing part. Neither change depends on the other: this one needs
`kirocrew-core` routed, by an operator today or by default after #51107.

## 3. Goals

- On an install that routes a mounted server, a member mount of that server reaches the
  shared backend through a broker stub when every condition of 5.1 holds.
- In every other case the mount is today's element, unchanged. One function decides
  which (5.1).
- The mount stays session-level. No other session of the same agent gets these servers.
- Every withhold keeps its answer: `agent.member_dispatch`, `agent.crew_panel`, a
  whole-server `disabled` and a per-tool `disabledTools`.
- On the shared backend, a Bot chat's short call waits for other chats' calls only
  while the backend's step pool is full, and a long call also while the long-call cap
  is reached (5.5).

## 4. Non-goals

- A change to the stub set, its default, or any `stub_overrides` answer. That is
  #51107's question.
- One stub for all of a chat's servers ([#43470](https://github.com/kirodotdev/KiroCrew/issues/43470))
  or a smaller stub ([#20640](https://github.com/kirodotdev/KiroCrew/issues/20640)).
- A change to what a verb of these servers may do, to their grants, or to any sandbox,
  mask or seal. Section 8 names the one change: where the server process runs.
- A change to what a stub does when gatewayd stops during a session (section 7).
- A Bot's conducting worker. It keeps today's element (5.2, open question 3).
- The `kirocrew-mate` mount, and #60943's worker tools on KAS. Both keep today's
  launch (open question 2).
- Member mounts on pi. They keep today's element (5.3, open question 4).
- Start time. This RFC claims processes and memory only.

## 5. Design

### 5.1 One owner of the choice

One new function owns the choice between a broker stub of server S and today's element
for a session: `member_mount_stub`, in a new module `mcp_gateway/member_mount_stub.py`.
The writer (`_member_session_element`) asks it, and every mount reaches the writer
(5.3), so no call site decides for itself or adds a check of its own. It returns the
stub element when every condition below holds, and `None` otherwise. On `None` the
writer builds today's element.

| Condition | Why |
|---|---|
| This session's agent overlay holds a member-mount stub for S that the rewriter vouches for (5.2) | The rewriter writes one only when S is in the stub set (`config.integration_sections._resolve_stub_servers`) and sharing is on (`mcp_gateway.enabled`) at gateway start. With sharing off, a stub would get a backend of its own and cost one more process per chat |
| S is in the stub set, and sharing is on, in the config the function reads | The rewriter keeps an agent's previous overlay when it cannot read the source spec or write the overlay (`mcp_gateway/rewriter.py`). Such an overlay can still hold S after the operator switched S off in MCP Management. Reading the config again keeps that switch |
| The session uses shared backends (`mcp_gateway/session_confinement.uses_shared_backends`) | A session at a tier stricter than `standard`, or an enforced harness under the credential mask, keeps today's element. Its stub would run S per chat anyway (`stub_fallback.fallback_exec`), and today's element keeps the agent-IPC pickup (`acp/ipc_pickup.py`, `PICKUP_SERVERS`) that a stub element never gets |
| The per-agent checks that `pooled_session_servers` runs on each stub admit it: the registry ceiling (`session_servers._registry_ceiling_exemptions`) and `agent.govern_shared_template_injected_servers` | In registry mode the ceiling withholds every stub but `kirocrew-core` and `kirocrew-cron`, because the client drops each entry the admin's catalog does not name. So there S keeps today's element |
| The session's array already holds a declared broker stub of the session's agent (`mcp_gateway/claim.stub_entry_agents`) | On the backends that carry a member mount (`ACP_BACKENDS_MEMBER_DISPATCH` and `ACP_BACKENDS_MEMBER_PANEL`, neither of which holds kiro), AcpRuntime sends its agent binding and its claim before `session/new` only when the declared array holds a stub (`runtime_session_setup._own_stub_session`), and the binding names the agents of those stubs. A member stub is wrapped from the same agent's overlay, so that binding and claim cover it too. Without a declared stub, a member stub would start unclaimed, and its strict calls would be refused until a later claim. AcpClient claims on every start and binds the agents of every stub in its `session/new` params, so it does not need this condition. The function still asks it there, so both clients follow one rule, and pi keeps today's element (5.3) |
| The session's stub token verifies as this session (`session_token_sig.verify_session_token`) | A stub names its session only by its token. `mcp_gateway/claim.mint_stub_session_token` returns a token even when `publish_session_token` could not sign or write its mapping (no SEL trust root, a failed write), and then no strict resolver can name the session. Today's element also carries `KIROCREW_SESSION_KEY` for that case. A mapping that is not published yet gives today's element too, never a stub that cannot name its session (5.3) |

The withholds stay where they are. Each call site asks them before it calls the writer,
as today (`runtime_session_setup._mount_member_panel`, the dispatch withhold on both
start paths, AcpClient's `_member_mount_withheld`), and a withheld mount gets neither
element.

The stub element is built as a declared stub is (`session_servers._acp_server_entry`,
then `attach_stub_session_token`). The writer then adds the instance env
(`providers/mirrors/identity.control_plane_instance_env`: the home override, the bound
port and its host), the pairs the codex mirror adds to a declared Crew stub. A member
element joins the array after the mirror's projection (on the create path, after
`mirrored.servers`), so no mirror adds those pairs, and no mirror's shape check
(`stub_env_binds`) reads the element, as for today's element. codex clears the child
env, so without those pairs the stub's per-chat fallback would not know which gateway
to call. The element carries no `KIROCREW_SESSION_KEY`: as on every stub, the token is
its only credential. On AcpRuntime's create path for a host that is not mirrored, the
writer also stamps the session's start priority (`attach_stub_start_priority`), as
that path stamps the declared stubs. So a cold start that a person waits on does not
queue its session control behind background starts. The load path, AcpClient and a
mirrored host stamp no declared stub, so they stamp no member stub either. Each call
site keeps its step that drops any same-named entry and then appends the element.

### 5.2 Part (a): the rewriter writes the stubs at gateway start

For each agent overlay it writes, the rewriter wraps the member-mount servers that are in
the stub set, and keeps them under an overlay key of their own. It uses the pattern of
`mcp_gateway/rewriter_spec.crew_added_stubs` and `CREW_ADDED_KEY`, which already do
this for the servers Crew adds to a custom agent. Because they are wrapped as a declared
server is wrapped, they get the same launch approval (a managed launch needs none,
`rewriter_launch._is_managed_launch`), the same target for gatewayd, and the same rules
in each pass.

The new key also gets the guard `CREW_ADDED_KEY` has. A session can write the source
folder of the crewmate service specs (the comment on that pass in `rewriter.py`), and
the pass copies a source spec's keys into its overlay. So the pass drops a copy of the
key that a source file carries, and records a digest of each map it wrote beside the
overlays, as `_CREW_PROVENANCE_NAME` does. `member_mount_stub` reads the key only
through a check like `vouched_crew_stubs`. A key that the record does not vouch for
gives today's element.

The key mounts nothing by itself. `pooled_session_servers` never returns it, so an
ordinary chat of the same agent gets no session control. That is why the mount is
session-level today (the comment on `MEMBER_DISPATCH_SERVER`), and why the stubs cannot
go in the overlay's `mcpServers`, whose stubs every session of the agent is sent.

The servers are `kirocrew-dashboard` and `kirocrew-panel`, and `kirocrew-work` once
#60943's worker-tools mount is on main. All three are in `MANAGED_STUB_FOLLOWERS` and
in the daemon's `CONTROL_PLANE_BACKENDS`. The code pull request names them once, beside
the writer. On KAS only the first two follow, and on pi none does (5.3). `kirocrew-mate`
is not in the writer's list, so its mount keeps today's element (open question 2).

The agents: a mount can run on several, so the key goes into every agent overlay the
rewriter writes. A mount runs on `kirocrew-mate-conductor` for every Bot chat, on a
user's own agent when a Bot chats on one (`mate_worker.member_chat_agent`), and, with
#60943, on an agent a conductor dispatches. A session whose agent overlay holds no
entry keeps today's element. A project agent (`session_servers._load_overlay_for_agent`)
and an agent the pass skipped are two examples. A Bot's conducting worker
(`members_parts/worker_conducts.mounts_session_control`) is a third. It runs on
`kirocrew-mate-worker`, whose overlay `mate_overlays.worker_overlay_spec` builds per
session with only `name` and `mcpServers`, so it keeps today's `kirocrew-dashboard`
element.

### 5.3 Part (b): the writer returns them

`_member_session_element` is the one writer that every session-level mount calls:
AcpRuntime's create and load paths, `runtime_session_setup._mount_member_panel`,
AcpClient's `_append_member_dispatch_server` and `_append_member_panel_server`,
`acp/member_goal_mount.py`, and the worker-tools element of #60943. So the choice lives
in one place, `member_mount_stub`, and no harness gains a branch. `member_goal_mount.py`
passes no new inputs, so the `kirocrew-mate` mount keeps today's element. The new step
runs only where the writer is called, inside the member branch, so the Kiro
construction path gains nothing (H13).

KAS takes `kirocrew-dashboard` and `kirocrew-panel` through this writer, as every other
harness does: the KAS hoist leaves a name that the session's array already carries
(`acp/kas_agents_session_hoist.hoist_servers_for_session`). The worker-tools mount is
different on KAS. There it is a managed entry that the session's projected spec
declares (#60943's `with_worker_tools`), and the hoist turns it into a direct element.
It does not call the writer, so on KAS it keeps today's launch (open question 2).

pi calls the writer too, but before its declared stubs join the array. pi has no
mirror, so `client_mcp_array._mirrorless_member_mounts` starts its member appends from
an empty array, and its declared stubs join only in its `session/new` and
`session/load` requests (`acp/client_start.py`, `_pooled_mcp_servers`). So on pi the
declared-stub condition of 5.1 does not hold, and the dashboard, panel and
worker-tools mounts keep today's element (open question 4).

To find the overlay entry, the function looks the overlay up exactly as that call site's
pooled lookup does (`session_servers._load_overlay_for_agent`): the same overlay
directory and agent, the scope keywords of
`agent_sdk/backends_mcp.overlay_project_scope(backend, work_dir)` (the work directory,
`markdown_specs`, `dispatchable_only`), and the `worker_session_key` that site passes.
So a project agent that shadows a user-level overlay, in any spec format the host
reads, gives today's element, as it gives no declared stubs. The function also needs
the session's shared-backend answer, the array built so far and, on the create path,
the start priority. It reads the stub set and the sharing flag from the loaded config
itself. The new inputs are optional, so a caller that does not pass them gets today's
element.

The token check (5.1) needs the token's mapping published before the array is built.
AcpRuntime publishes it first on its create, load and mirrored starts
(`runtime_session_setup._own_stub_session`). AcpClient publishes it later, right
before `session/new` (`client_mcp_array._claim_stubs_before_session`), after
`_prepare_session_mcp`, or `_session_mcp_servers` on a cold cache, has built the array.
So the code pull request moves AcpClient's publication ahead of the array build, off
the loop, and leaves its claim before `session/new`. A start with no session key yet,
such as a warm-pool start, publishes nothing, so its member mounts keep today's
element.

The choice goes in the new module `mcp_gateway/member_mount_stub.py`, with the new
key's drop and digest beside it, because `mcp_gateway/rewriter.py` is past 1,600 lines.
The writer in `members_parts/member_sessions.py` calls the function, part (a) wraps the
stubs in `mcp_gateway/rewriter_spec.py`, and the one moved publication is in
`acp/client_mcp_array.py`. Each call site passes the new inputs on its existing
call line, at zero net lines: `acp/runtime_session_create.py` is at the 2,000-line cap
(`scripts/check_file_line_cap.py`), and `acp/client_mcp_array.py` and
`acp/runtime_session_setup.py` are past 1,600 lines. If the inputs do not fit on those
lines, `acp/runtime_session_create.py` is split in a pull request of its own first.

### 5.4 What stays as today

- Today's element, unchanged, whenever 5.1 does not hold.
- The grants. They name tools by server name, and the stub element keeps the server's
  name. The code pull request's KAS create case checks that the grants reach the stub.
- A gateway that is down when the chat starts. The stub then runs the server per chat
  (`stub_fallback.fallback_exec`) with this session's token and this gateway's instance
  env, so the server names this session and calls this gateway, as today's element
  does. A gatewayd stop later in the session is a change (section 7).

### 5.5 Phase 0: each call runs in its caller's lane

A shared backend's stdio loop runs one call at a time, on one worker thread, for every
chat it serves (`mcp_shared_dispatch`, and `docs/architecture/mcp.md`, "A tool that only
waits returns a `DeferredTool`"). Today each Bot chat's copy serves one chat. With this
RFC, one `kirocrew-dashboard` backend and one `kirocrew-panel` backend serve every Bot
chat whose mounts become stubs (5.1). A chat's call then waits for every call queued
before it, and past `PENDING_CALLS_MAX` (32) queued calls the loop refuses new ones as
busy.

Most verbs of both servers make one or a few loopback HTTP calls, each with the client's
10 s or 30 s default timeout (`mcp_core_parts/gateway._get`, `_post`). Two verbs of
`kirocrew-dashboard` wait longer: `session_broadcast` up to 110 s
(`BROADCAST_DELIVERY_BUDGET_SECS` plus `BROADCAST_RESPONSE_MARGIN_SECS`), and
`session_generate_title` up to 120 s (`GENERATE_TITLE_TIMEOUT_SECS`). A call queued
behind one of them can pass kiro-cli's 120 s per-call timeout (`KIRO_CLI_MCP_TIMEOUT_MS`)
and fail.

#60945, another contributor's open pull request, measured this queue on the pooled
`kirocrew-work`: on a host with about a hundred sessions, a call waited about 95 s in
the median before it started. It proposes a fix built on `DeferredTool`. The server's
loop entry validates on the worker, then returns a deferred whose one step runs the
handler on the loop's step pool, in a lane per caller. Calls of different chats run side
by side, one chat's calls keep their order, and at most half the pool runs the long
`accept_eval` calls (#60945's `LONG_CALLS_MAX`).

Phase 0 is a pull request of its own that gives both servers those lanes, with
`session_broadcast` and `session_generate_title` capped as `accept_eval` is. It reuses
#60945's lane code once that is on main, moved where all three servers can import it,
and carries no copy. If #60945 closes without merging, Phase 0 builds the lanes in a
shared module. Phase 0 changes no tool, argument or answer. On a per-chat copy it
changes only the thread a handler runs on.

The lanes still have a limit: the pool size. Each backend's loop builds one step pool
of `DEFERRED_STEP_WORKERS` (8) threads (`mcp_shared_dispatch._StepPool`), and long
calls take at most half of them (`max(1, DEFERRED_STEP_WORKERS // 2)` in #60945). With
8 calls running, a ninth waits for a free thread. With 4 long calls running, a fifth
long call waits for one of them to end, and can then pass kiro-cli's 120 s limit. Short
calls keep the other half of the pool, so they do not wait behind long calls. #60945
leaves the same limit on `kirocrew-work`. Here it needs more than four Bot chats to
broadcast or generate a title at the same moment. On a slow gateway, a verb that
resends a lost reply (`mcp_session_once`, up to 3 attempts at the 30 s default) can
also hold a thread for about 92 s, and the same pool limit applies to it.

### 5.6 The tool policy is read once per mount

A pooled backend reads a session's tool policy once per mount, so a policy change
reaches a Bot chat at its next start, as it does today. The shared resolver
(`mcp_shared_policy._resolve_tool_policy`) keys its policy cache by the session key
and the connection's tenant nonce (`mcp_caller.tenant_nonce_from_meta`). gatewayd
mints that nonce for each stub connection (`mcp_caller.new_tenant_nonce`, in
`mcp_gateway/daemon/identity`) and sends it beside the caller block. Each start of a
chat starts its stubs again, so each start reads the policy again. A call with no nonce
keeps today's key. The change sits in the shared resolver, so every pooled backend follows
the same rule. It is part of the code pull request, because the move in this RFC is
what makes a Bot chat's session control depend on it.

## 6. Migration plan

**Phase 0: lanes for both servers.** One pull request, before the code pull request
(5.5). Its exit cases, with a fake gateway that holds calls open until the test lets
them go:

1. One chat's `session_broadcast` is held. A `session_status` call from another chat on
   the same loop is answered first, and the broadcast is answered once it is let go.
2. Long calls from other chats fill the long-call cap. A `session_status` call from one
   more chat is still answered, and one more `session_broadcast` starts only after a
   held long call is let go.
3. Calls from other chats hold all `DEFERRED_STEP_WORKERS` threads. One more call
   starts only after a held call is let go, and is then answered.

The tests wait on signals, never on time.

**Phase 1: the code pull request.** One pull request with at most two commits. It opens
only after Phase 0 is on main and this RFC is on main as `accepted`, because the pull
request template does not count an RFC that ships in the same pull request. It carries
parts (a) and (b), the tool-policy key (5.6), the guard test, and, in the same commit,
the docs it makes stale:
`docs/architecture/mcp.md` ("Managed servers that follow kirocrew-core"),
`docs/system-specs/modules/session-control.md`,
`docs/system-specs/modules/security.md` (the shared-backend paragraph) and
`docs/system-specs/modules/acp-client.md`.

Exit criteria, as tests in `test/scale_budget/test_member_mounts_budget.py`. Each test
builds the `session/new` `mcpServers` array for a Bot chat through each caller: the
create and load paths on KAS and on codex, and the AcpClient path on a backend with a
mirror. Row 6 also runs a pi start. Each runs under an isolated `KIROCREW_HOME`, with
`crew_panel_enabled` patched to true and both disabled-server readers patched to empty,
so no read of the host can drop a mount.

One test matrix covers `member_mount_stub`. Its first row is exit case 1, each of rows
2 to 7 makes one condition of 5.1 false, and row 8 covers the tool-policy key (5.6).

1. Every condition holds (vouched member-mount stubs in the overlay, the servers in the
   config's stub set, a declared broker stub in the array, a token that verifies, and a
   fake gateway): the array holds exactly one `kirocrew-dashboard` element and exactly
   one `kirocrew-panel` element. Each is a broker stub (its argv runs
   `mcp_gateway.STUB_MODULE`). Its env holds this session's `STUB_SESSION_TOKEN_ENV`
   pair and the instance env, and no `KIROCREW_SESSION_KEY`. On the KAS create path of
   a foreground start it also holds the start-priority pair (`START_PRIORITY_ENV`), as
   the declared stubs of that array do. No element's args name `mcp-dashboard` or
   `mcp-panel`. The test counts each server by name, so an array with no member mount at
   all fails it. The KAS create case runs the hoist too, and checks that the stubs stay
   in the array once each. On the AcpClient path the token's mapping comes from the
   start's own publication, never from the test, so a start that publishes after it
   builds the array fails the row.
2. No vouched stub: no overlay entry (a project agent, a conducting worker on
   `kirocrew-mate-worker`), a source spec that carries the new key, or an overlay key
   that the provenance record does not vouch for.
3. The config does not route S: S not in the stub set, sharing off, or
   `stub_overrides["kirocrew-panel"] = false` while a kept overlay still holds its stub.
4. Registry mode: the ceiling admits no stub of S.
5. Confined: `uses_shared_backends` is false.
6. No declared broker stub in the array: only `kirocrew-dashboard` and
   `kirocrew-panel` routed, or a pi start, which builds its member mounts before its
   declared stubs join the array (5.3).
7. No token, or a token whose mapping does not verify (no SEL trust root in the test
   home, or a mapping not published yet).
8. Policy: two starts under one member key, with a `managedToolPolicy` change between
   them. The second start's connection reads the policy again, so its tool list
   follows the change. The row counts policy reads, never time.

Rows 2 to 7 each expect today's element, equal to what main builds. Three cases sit
outside the matrix, because they test the callers and the stub, not the choice:

- Leak: a session of the same agent that is not a member session gets neither server.
- Withheld (`agent.crew_panel` false, `disabled`, or a `disabledTools` entry): no panel
  element of either shape.
- Gateway down at start: the stub element's env, applied over a cleared env as codex
  clears it, gives `stub_fallback.fallback_exec` a server env that names this session
  (the token) and this gateway (the instance env).

Each case counts elements or env pairs, never time (`test/scale_budget/conftest.py`).
The guard lands with its fix, so it needs no `MARKERS.md` row. When gatewayd stops
during a session, the stub runs the code every routed server runs, pinned by
`test/test_stub_reconnect_queued_calls.py` and `test/test_stub_bridge_liveness.py`. The
code pull request changes no stub code and adds no copy of those tests. Before each
push it runs `HARNESS_BASE_REF=origin/main python3 scripts/check_harness_parity.py` and
`scripts/check_file_line_cap.py`. Its Real-machine verification runs on one host, on the
base and then on the head, with `kirocrew-core` routed and the same Bot chats open. It
reports the full `mcp-dashboard` and `mcp-panel` processes per Bot chat (2 on the base,
and 0 on the head for each Bot chat where 5.1 holds), the stub count, the total anon
memory of these servers, and the anon memory of one shared backend beside one per-chat
copy, which checks the estimate in 2.1.

**Order with the open work.**

- This RFC lands first, as a draft. Phase 0 follows #60945. The code pull request opens
  after this RFC is accepted and Phase 0 is on main.
- [#60945](https://github.com/kirodotdev/KiroCrew/pull/60945) is expected to land
  before Phase 0. We do not edit it. Two other open pull requests edit the files Phase 0
  touches, and Phase 0 rebases over them:
  [#56301](https://github.com/kirodotdev/KiroCrew/pull/56301) and
  [#56622](https://github.com/kirodotdev/KiroCrew/pull/56622) (both change
  `mcp_dashboard_session_runs.py` and `mcp_dashboard_tool_list.py`).
- [#60943](https://github.com/kirodotdev/KiroCrew/pull/60943) is expected to land
  first. It builds Phase 1 of the accepted
  [rfc-dispatched-agent-worker-tools.md](rfc-dispatched-agent-worker-tools.md) and is in
  review now. The code pull request then rebases over it and adds the worker-tools
  element to the matrix. If the code pull request is ready first, it lands first. The
  worker-tools element then keeps today's launch, because the writer's new inputs are
  optional, and a follow-up pull request of ours passes them at its call sites after
  #60943 merges. We do not edit #60943.
- [#51107](https://github.com/kirodotdev/KiroCrew/pull/51107) is independent, in either
  order.
- These open pull requests touch the code pull request's files. It rebases over them
  and does not edit them:
  [#46695](https://github.com/kirodotdev/KiroCrew/pull/46695) (AcpClient's two member
  append functions),
  [#62564](https://github.com/kirodotdev/KiroCrew/pull/62564) (the create and load
  paths), [#57289](https://github.com/kirodotdev/KiroCrew/pull/57289)
  (`select_provider_backend` in `members_parts/member_sessions.py`) and
  [#55072](https://github.com/kirodotdev/KiroCrew/pull/55072) (the AcpClient array and
  `acp/runtime_session_setup.py`).
  [#60025](https://github.com/kirodotdev/KiroCrew/pull/60025) and
  [#62154](https://github.com/kirodotdev/KiroCrew/pull/62154) are already on main at the
  audited commit.

## 7. Backward compatibility

Config and wire: compatible. No key, field, route, tool name or wire shape changes, and
nothing a config accepts is refused. An older build never reads the new overlay key. An
install that does not route these servers sees no change.

Behaviour, where `member_mount_stub` returns a stub (5.1): a Bot chat's mount becomes
that stub, with the same tools, names and grants. Two things then change for that
chat. Both already hold for every other routed server of that chat, such as
`kirocrew-core`.

1. Its calls share the backend's loop with the calls of every other chat it serves.
   After Phase 0, a call waits for the earlier calls of its own chat. A short call
   waits for other chats' calls only while the step pool is full. A long call also
   waits while four other long calls run, and can then pass kiro-cli's 120 s limit
   (5.5).
2. The server depends on gatewayd. When gatewayd stops or restarts during the session
   (a stub change that restarts the broker,
   `slack/gateway_runtime/mcp_broker._apply_mcp_stub`, or a crash),
   the stub fails each call in flight with "Gateway restarted; this call was failed so
   it would not hang. It may have run already: check before you run it again." Then it
   reconnects. If the reconnect fails, the chat loses the server until its servers are
   mounted again, for example at the next turn after an MCP change marks the session
   (`mcp_hot_reload.mark_sessions_for_mcp_change`). A planned stop first waits for calls
   in flight for up to `DRAIN_SECS` (10 s). Today's copy is the harness's child and does
   not depend on gatewayd.

A policy change still reaches the chat at its next start, as it does today (5.6).

To get today's topology back for one server, switch it off in MCP Management
(`stub_overrides`). The writer then builds today's element for that server (5.1), so it
runs per chat again from the next session start.

## 8. Security considerations

1. **Where the server process runs.** Today a member mount's server is the harness's
   child. On Linux and macOS it therefore runs inside the session's own OS sandbox, and
   the default `agent.sandbox: auto` is the `standard` tier. With this RFC, where
   `member_mount_stub` returns a stub (5.1), gatewayd runs the server by direct exec,
   outside every session sandbox. First gatewayd attests the launch as Kiro Crew's own
   (`mcp_gateway/daemon/control_plane._spawns_own_control_plane`: the binary by real
   path, the argv exactly, no `LD_*`, `DYLD_*` or `PYTHON*` env, no import root that
   shadows `kiro_crew`). Then `backend._sandboxed_backend_argv` returns the argv
   unwrapped (`managed_control_plane`). Every other shared backend runs in the global
   `standard` sandbox (`docs/system-specs/modules/security.md`, the shared-backend
   paragraph). On Windows nothing moves, because no backend is sandboxed there. The
   server process then lives as long as gatewayd, not as long as the chat (section 7).

   `kirocrew-core` and `kirocrew-cron` already run this way on every install that routes
   them, and so do the declared copies of these two servers (team lead, conductors,
   dashboard manager) when they are routed. What is new is that session control and the panel run
   this way for a Bot's chat.

2. **What that process carries.**
   - `kirocrew-dashboard`: the session-control verbs (`mcp_dashboard.SESSION_CONTROL_TOOLS`,
     gated on a strictly verified caller). These create, drive or stop another session:
     `session_create`, `session_fork`, `session_send`, `session_broadcast`,
     `work_dispatch`, `session_stop`, `session_close`, `session_end_wait`,
     `session_retry`, `session_continue`, `session_revive`, `session_reload`,
     `session_set_model`, `session_adopt`, `session_handoff`, `session_release`,
     `session_queue` and `session_run_queued`. The set also holds reads
     (`session_status`, `session_summary`, `session_read_message`,
     `session_history_list`, `crew_list`, `worker_capabilities`) and labels
     (`session_rename`, `session_set_color`, `session_set_note`,
     `session_generate_title`, `session_move_to_column`). The server also carries the
     folder, tag and board verbs (`chat_folder_*`, `chat_tag_*`, `chat_session_pin*`).
   - `kirocrew-panel`: `panel_publish`, `panel_templates` and the Dashboard page verbs
     (`dashboard_fields`, `dashboard_types`, `dashboard_write`, `dashboard_save`,
     `dashboard_templates`, `dashboard_preview`, `dashboard_apply`,
     `dashboard_rollback`, `dashboard_snapshot`).
   - `kirocrew-work` moves the same way with #60943, on every harness but KAS and pi
     (5.3). The mount grants `work_brief` and `work_report`, and each is an HTTP call to
     a gateway route, as in point 3.

3. **Why the reach of a call does not change.** Every verb of both servers is an HTTP
   call to a gateway route (`/api/session-control/*`, `/api/work-ledger/record` for
   `work_dispatch`, `/api/agent-panel/*`,
   `/api/chat/*`), and the gateway decides it (`authorize_target`, the session-control
   gate). No verb opens a file whose path a tool argument names: at the audited commit
   no `mcp_dashboard*.py` or `mcp_panel*.py` file calls `open`, `Path` or `read_text`.
   So the sandbox around today's copy fences Kiro Crew's own code, not a reach that a
   caller can steer. The risk the move takes: a defect in either server's own code would
   run outside the session's sandbox, as a defect in a routed `kirocrew-core` does today.

4. **Identity.** Today's copy names its session from its launch env. A pooled backend
   names the caller on each call from the block gatewayd injects (`_meta.kirocrew.caller`).
   The loop installs that block before the handler runs (`_run_tool` inside
   `mcp_shared_dispatch._run_stdio_dispatch_loop`). Both resolvers read it first: the
   strict one that every decision uses, and the lenient one that labels the SEL
   invocation line (`mcp_core_parts/identity._resolve_session_key_strict` and
   `_resolve_session_key`).
   Both servers advertise `kirocrew.caller-identity` (`ADVERTISE_CALLER_IDENTITY`) and
   are classified pool-safe (`mcp_discovery_managed._MANAGED_SERVERS_CALLER_AWARE`,
   `MANAGED_STUB_FOLLOWERS`, `docs/system-specs/modules/mcp-shareability.md`), and
   gatewayd hands each the session's token (`CONTROL_PLANE_BACKENDS`). With Phase 0
   each call runs as a deferred step, and every step runs with its own call's caller
   installed (`mcp_shared_calls.DeferredTool`).

5. **Scope.** Only the session-level writer returns the stub, so the stub reaches only
   sessions that have the mount today: a Bot's DM thread, on whichever agent it runs,
   and, with #60943, a chat a conductor dispatches. A Bot's conducting workers keep
   today's element (5.2). The stub never sits in the overlay's `mcpServers`, so no
   ordinary chat of the same agent gains session control.

6. **Confined sessions keep today's copy.** A session at a tier stricter than
   `standard`, or an enforced harness under the credential mask, does not use shared
   backends (`uses_shared_backends`). It keeps today's element, inside its own sandbox.

7. **The operator decides.** The move happens only where the server is in the stub set:
   an operator routed `kirocrew-core`, or a maintainer accepts a default that routes it
   (#51107). An operator who switches one server off in MCP Management keeps it per
   chat from the next mount, because `member_mount_stub` reads the config again (5.1).
   This RFC adds no sharing path and no launch. The launch is the managed one
   (`rewriter_launch._repair_control_plane_entry`), the token travels the way every
   stub's token does (`attach_stub_session_token`), the new overlay key has the
   provenance guard that `CREW_ADDED_KEY` has (5.2), and no grant, withhold, mask or
   seal changes.

## 9. Alternatives considered

1. **Write the stubs into the overlay's `mcpServers`.** Every session of that agent is
   sent those stubs, so ordinary chats of the agent would gain session control. That is
   the reason `rewriter_spec.CREW_ADDED_KEY` exists.
2. **Drop `opt_in` from both servers, so that specs declare them.** Every session of
   every agent would then carry session control. `opt_in` exists to prevent that: it
   makes each server an assignable set, not an always-on capability
   (`agent._MANAGED_MCP_SERVERS`).
3. **One stub map for all agents, beside the overlays.** The call sites would need no
   overlay-scope inputs, and the registry ceiling and the shared-template check are one
   call each. But a stub carries the agent it was wrapped for (`--agent`, which
   `stub_register.build_register_payload` sends on its Register frame), and one map
   would carry no session's agent. The per-agent pass already wraps, approves and
   records each agent's stubs (5.2), so the member stubs reuse it as it is.
4. **An addendum to #51107.** #51107 is another contributor's open draft, the RFC README
   defines no addendum shape, and this change holds without #51107.
5. **Wait for one stub per chat (#43470).** That issue has no pull request, and it
   changes what a stub costs, not which servers each chat starts.
6. **More worker threads on the two backends, in place of Phase 0's lanes.** One chat's
   calls would run out of order, and long calls would have no cap, so a few long calls
   could hold every thread. The lanes keep each chat's calls in order and keep half the
   pool for short calls. Both have a limit, the pool size (5.5).

## 10. Open questions

1. Is the move in section 8 acceptable for session control and the panel, on the same
   footing as `kirocrew-core`, with the two changes in section 7? This is the decision
   the RFC asks for.
2. Should a later change cover the `kirocrew-mate` mount, and #60943's worker tools on
   KAS? Proposed: not in this change, because neither is on the measured path in 2.1.
   The `kirocrew-mate` mount keeps today's element. Moving it needs its own review of
   the mate tools that read a file the caller names, and of mate's 90 s picture wait
   (`PICTURES_TIMEOUT`). On KAS the worker tools are a managed entry of the projected
   spec. Covering them there would put the vouched stub in the session's array and its
   name in the projection's stub names, while the projected spec keeps their tools and
   grants.
3. Should a Bot's conducting worker follow too? That needs
   `mate_overlays.worker_overlay_spec` to carry the new key for the worker's session.
   Proposed: a follow-up after the code pull request, so that this change stays small.
   Until then a conducting worker keeps today's element.
4. Should pi's member mounts follow too? AcpClient claims on every start and binds the
   agents of every stub in its `session/new` params, so pi needs no new check. Its call
   site would pass its pooled stubs as the array built so far (5.3). Proposed: a
   follow-up after the code pull request. Until then pi keeps today's element, and
   matrix row 6 pins that.
