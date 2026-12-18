---
title: Kiro Crew's own MCP servers run once per machine, not once per chat
status: draft
author: arm-pz
created: 2026-12-11
last-audited: 2026-12-11
audited-at: 5ed3ae3c
doc-pr: null
implementation-prs: []
tracking-issues: [51099, 11022]
supersedes: []
superseded-by: []
---

# RFC: Kiro Crew's own MCP servers run once per machine, not once per chat

Status: draft. Nothing built; this document changes no code. It answers
[#51099](https://github.com/kirodotdev/KiroCrew/issues/51099) and asks a maintainer to
accept one changed default: `kirocrew-core` is routed through the MCP gateway unless the
operator has said otherwise. It lands first because it changes a shipped default, and
the First Principles lane reads that decision off the base branch. Code references
were read at `5ed3ae3c` and, for what the reporter runs, at the `v0.14.3` tag.

## 1. Summary

With the shipped config, every chat session starts its own copy of each of Kiro Crew's
managed MCP servers (`kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`,
`kirocrew-work`, `kirocrew-mate`, `kirocrew-dashboard`, `kirocrew-panel`, ...). Three
live sessions run three of each. All of them are caller-aware and already classified
shareable, and routing them is already supported: an operator who switches
`kirocrew-core` on in MCP Management gets one shared backend per server for every chat.
This RFC makes that the default when backend sharing (`mcp_gateway.enabled`) is on,
which it is by default.

## 2. Motivation

### 2.1 What a 16 GB Windows machine shows

[#51099](https://github.com/kirodotdev/KiroCrew/issues/51099) (Windows 11, 16 GB, ASUS
ROG Ally, 0.14.3 desktop app, shipped config with `session.pool_size: 0`): with 2-3
active chats, 29 `python.exe` processes, 19 of them duplicate managed servers, each
running `-s -P -m kiro_crew mcp-<name>`:

| Server | Copies |
|---|---:|
| `mcp-core`, `mcp-cron`, `mcp-guide`, `mcp-work`, `mcp-mate` | 3 each |
| `mcp-dashboard`, `mcp-panel` | 2 each |

Available memory fell below `agent.spawn_min_memory_gb` (2.0), so new work queued at the
admission gate while `pagefile.sys` thrashed. A copy count of 3 for the always-mounted
servers and 2 for the opt-in ones is what one copy per session predicts.

### 2.2 Why, in the code

1. **The stub roster is empty by default.** `McpGatewayConfig.stub_servers`
   (`config/integration_sections.py`) defaults to `[]`, and `_resolve_stub_base` adds
   `MANAGED_STUB_FOLLOWERS` only when `MANAGED_STUB_LEADER` (`kirocrew-core`) is
   stubbed by the roster or by `stub_overrides`. Neither happens on a default install.
2. **Auto-share skips the managed servers on purpose.** `mcp_gateway/auto_share.py`
   stubs every undecided stdio server at gateway start (the 0.15.0 default), but
   `candidates` excludes every `kirocrew-*` name because those "follow their own
   roster", and that roster is the empty one in point 1.
3. **Nothing else adds them.** `mcp_gateway/seed.py` (`plan_seed`, `apply_seed`) would
   turn a shareable verdict into a config write, but no production code calls it.

So an unrouted managed server is declared directly in each session's agent spec and the
session's harness launches it, once per session. `mcp_gateway.enabled: true` changes
nothing for it, because that switch governs sharing over the stub set and the stub set
does not contain it. The same three facts hold at `v0.14.3`.

### 2.3 Why the managed servers are safe to share

`docs/system-specs/modules/mcp-shareability.md` ("session_bound_by_construction")
records that all eleven managed servers advertise and consume the injected caller block
and are listed in `_MANAGED_SERVERS_CALLER_AWARE`, and that
`_MANAGED_SERVERS_ADVERTISING_BUT_WITHHELD` is empty. `MANAGED_STUB_FOLLOWERS` already
names the eight that follow the leader. `kirocrew-computer` (tenant-nonce gated) and
`kirocrew-secrets` (opt-in, credential-bearing) do not follow, and this RFC leaves them
alone. On Windows a shared backend runs unwrapped
(`backend._sandboxed_backend_argv` returns the argv unwrapped on `IS_WINDOWS`), exactly as a
per-chat copy does there, so sharing narrows nothing.

## 3. Goals

- On a default install with sharing on, each managed follower runs as one backend per
  launch identity for the whole machine, whatever the number of chats.
- An operator's existing decision about `kirocrew-core`, on or off, is never changed.
- Turning sharing off (`mcp_gateway.enabled: false`) and restarting the gateway still
  restores today's topology.

## 4. Non-goals

- **Retuning memory defaults for small machines** (the rest of #51099's expected
  behaviour and [#11022](https://github.com/kirodotdev/KiroCrew/issues/11022)). Most of
  what was proposed there is already adaptive or was deliberately moved away from:
  - `session.eager_spawn` pre-spawns only within a memory allowance and evicts idle
    pre-warms in the critical band (`dashboard/chat_turn/eager_spawn._admit_prefetch`).
  - `resource_limits.max_memory_mb` unset already means a host-proportional ceiling
    (`sandbox_cgroup._default_max_memory_mb`).
  - `memory.embedding_idle_evict_secs` already resolves `"auto"` to 600 s on a machine
    with 16 GiB or less
    ([rfc-small-machine-embedding-release](rfc-small-machine-embedding-release.md)).
  - `mcp_gateway.host_budget_max_procs` `0` already derives its ceiling from host memory
    (`host_budget.resolve_limits`).
  - `session.watchdog_rss_max_mb` moved from 1536 to 4096 in #16393 because 1536
    recycles ordinary sessions after one heavy turn (`superseded_defaults.py`).
  - `session.harness_background_hold_secs` is read only on the Claude backend.

  Anything still worth tuning once this lands is measured and proposed separately.
- **`agent.spawn_min_memory_gb`** stays 2.0.
- **Third-party servers.** Their routing is auto-share's and is unchanged.

## 5. Design

### 5.1 The rule

`_resolve_stub_base` treats `kirocrew-core` as stubbed when all of these hold:

| Condition | Why |
|---|---|
| `mcp_gateway.enabled` is true | Turning off sharing stops pooling, but new chats still use stubs with private backends until the gateway restarts. Restart the gateway to apply the new routing and restore direct per-chat launches for servers routed only by default. |
| `stub_overrides` has no entry for `kirocrew-core` | An operator's on or off is theirs; an off written by MCP Management holds. |
| `cwd_use` does not answer `kirocrew-core` `uses_cwd` | The existing last-step drop in `_resolve_stub_servers` keeps working. |

The followers then join through the existing `_resolve_stub_base` path, with every
per-follower override honoured as today. The roster on disk is not rewritten: the
leader is part of the default layer, like the followers are, so no config file changes
and no materialized value has to be told apart from a choice
(`docs/system-specs/modules/config.md`, "Superseded Defaults").

### 5.2 What a default install starts running

- The MCP gateway daemon, which today starts only when something is stubbed ("The broker
  starts iff something is stubbed", `docs/architecture/design-notes/mcp-stub-decoupling.md`).
  On an install with any third-party stdio server it already runs since 0.15.0.
- One stub per (managed server, session) in place of one full server per (managed
  server, session). The design note measured a stub at about 15.3 MB PSS.
- One backend per managed server, shared by every session.

The design note's reason not to stub by default was cost: "a daemon plus one proxy
process per (server, session) to an install that asked for neither". For the managed
servers the per-session process already exists. Routing replaces a full interpreter
running the server with a stub, so the cost argument points the other way here. Phase 0
measures it.

### 5.3 What the operator sees

MCP Management already renders the effective stub set, so the managed servers show as
routed, and switching `kirocrew-core` off there writes
`stub_overrides["kirocrew-core"] = false`. That restores per-chat copies of
`kirocrew-core` and of every follower routed only by inheriting from it; a follower
the operator switched on by itself (its own `stub_overrides` entry of `true`) stays
routed until its own entry is switched off too. No new key, no new UI.

A `config.local.json` that sets `mcp_gateway.stub_overrides` or
`mcp_gateway.stub_servers` (such as the Phase 0 override below) owns those routing
settings, so MCP Management refuses the toggle: `api_mcp_gateway_set_stub`
(`dashboard/handlers/mcp_gateway_stubs.py`) answers 409 with code
`overlay_owns_stub_servers`. To roll back such a machine, remove that key from
`config.local.json`; after that the toggle writes again.

## 6. Migration plan

**Phase 0: measure (no code).** On a 16 GB Windows machine and on macOS or Linux, with
the shipped config and then with `{"mcp_gateway": {"stub_overrides": {"kirocrew-core":
true}}}` in `config.local.json`, open three chats and record per server the process
count and summed working set or PSS (stubs included), and the daemon's own size.
A run in which a stub fell back (`stub_fallback`) is recorded apart from the
healthy-gateway runs.
Exit: a table in this document; the RFC is withdrawn if routing does not reduce the
total at three chats.

**Phase 1: the default (one PR).** Change `_resolve_stub_base` as in 5.1, update
`mcp-stub-decoupling.md`, `docs/architecture/mcp.md` ("Managed servers that follow
kirocrew-core") and the `stub_servers` field help. Exit criteria, as tests:
- sharing on, no override: the resolved stub set contains `kirocrew-core` and every
  `MANAGED_STUB_FOLLOWERS` name;
- `stub_overrides["kirocrew-core"] = false`: the set contains none of them, except a
  follower with its own override of `true`;
- `mcp_gateway.enabled: false`: unchanged from today;
- a follower override of `false` removes only that follower;
- the persisted roster is byte-identical before and after a load.

Real-machine verification on the #51099 hardware: three chats show one `mcp-<name>`
backend per managed follower.

## 7. Backward compatibility

Compatible. No key is renamed or removed and nothing a config accepts is refused. An
install that stored a decision about `kirocrew-core` keeps it. An install with sharing
off sees no change. The only change is the topology of an install that has made no
decision, and switching `kirocrew-core` off in MCP Management restores it. A
gateway that fails to start leaves every chat its tools: while it is down, every
routed server's stub runs its own per-chat copy (`stub_fallback`), Kiro Crew's
servers included. On macOS and Linux the stub execs into that copy, which is today's
topology. On Windows, which has no in-place exec, the stub stays alive as the copy's
parent (`_fallback_spawn_child`), and so does a stub that filters its server's tools
on any platform (`_fallback_filtered_child`): such a server costs two processes per
chat until the gateway is back, one more than a direct launch.

## 8. Security considerations

Pooling the managed servers is a configuration the product already supports and
documents, with per-call caller identity (`mcp-shareability.md`). This RFC adds no new
sharing path and no new launch: a managed server's launch comes from the managed
source (`rewriter_launch._repair_control_plane_entry`), and `gatewayd` keeps
`kirocrew-core` and `kirocrew-cron` under its control-plane checks
(`_spawns_own_control_plane`). `kirocrew-computer` and `kirocrew-secrets` are not
affected.

The one change in confinement is on macOS and Linux. A shared backend whose launch the
daemon attests as Kiro Crew's own runs by direct exec, outside the per-session OS
sandbox (`backend._sandboxed_backend_argv` with `managed_control_plane`), because it is
first-party and needs the owner port. A per-chat copy started by the session runs
inside that session's sandbox, when the session has one. Routing therefore moves these
servers out of the per-session sandbox, as it already does for every operator who
routes `kirocrew-core` today. On Windows nothing changes, since no backend is sandboxed
there (section 2.3).

## 9. Alternatives considered

- **Route the managed servers on small machines only.** This keeps the larger-machine
  topology, but it gives two topologies to support and test for a server set whose
  shareability does not depend on memory. Phase 0's numbers decide; this RFC proposes
  every host.
- **Call `seed.plan_seed` at gateway start.** It writes the roster on disk, the
  materialized-default problem this design avoids.
- **Lower memory defaults on 16 GB Windows machines instead.** This treats the symptom.
  Section 4 lists why most of those knobs are already adaptive.

## 10. Open questions

1. Does Phase 0 show a net saving at one chat, or only from two chats on? If only from
   two, is that enough, given a single chat still pays for the daemon?
