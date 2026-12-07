---
title: Record each MCP server Kiro Crew withholds from a bot's worker session
status: draft
author: buluoray
created: 2026-12-07
last-audited: 2026-12-07
audited-at: bd971ca459
doc-pr: null
implementation-prs: []
tracking-issues: [48504]
supersedes: []
superseded-by: []
---

# RFC: Record each MCP server Kiro Crew withholds from a bot's worker session

**Status:** draft. Nothing is built, and this document changes no code. It answers
[#48504](https://github.com/kirodotdev/KiroCrew/issues/48504), and acceptance is
requested from a maintainer. Every claim was checked at `origin/main` `bd971ca459`;
citations name a file and a symbol.

## Summary

A bot is told what its worker can use from the worker's spec. The worker's running
session can lack a server that the spec has, because Kiro Crew's own code decided
not to hand that server to the session. Today that decision leaves no trace that the
bot can read, and for some drop points no trace at all.

This RFC proposes that each such decision writes a record, with a reason code, into
the session's MCP report (`acp/mcp_session_report.py`). The bot's three capability
surfaces then say "not loaded" only for a server with a record, and say why:

- the hand-off line (`mate_capability_catalog.dispatch_summary`);
- `find_capabilities`;
- `request_capabilities`.

Nothing is inferred from a server being absent from the report.

## Why not infer it from absence

[#48505](https://github.com/kirodotdev/KiroCrew/pull/48505) tried that: "the spec
mounts it and a settled report never names it". Review found four separate ways that
called a healthy server not loaded:

1. A reload was still owed after a capability change.
2. The report came from a session that had already ended.
3. The report's own cleaning (`sanitize_sink_text`) spelled the name differently from
   the spec.
4. Entries Kiro Crew records itself (`record_pruned`) counted as proof that the host
   had reported.

Each was fixable, but together they show that absence is not evidence: every path
that fills, keeps or cleans the report can break it. #48505 is withdrawn in favour of
this design.

## Where a server can be withheld today

Harnesses that run a bot's worker: KAS, Claude, Codex and Pi
(`agent_sdk/backends_members.py` `ACP_BACKENDS_MATE_WORKER_KIT`). "Notice" below means the session-start text in
the worker's own chat, which the bot does not read.

| # | Harness | Where | Condition | Logs | Written to the report today |
|---|---|---|---|---|---|
| D1 | KAS | `acp/kas_agents_mcp_servers.py` `_project_mcp_servers`, the `registry_withheld` branch | The registry policy keeps a user server out of `customAgents` | INFO | No (notice via `withheld_out`) |
| D2 | KAS | `_project_mcp_servers`, the `mcp_server_muted_in_any_store` branch | The entry is muted, or a config scope mutes it | INFO | A muted entry is in `states.disabled`; a scope mute is notice only |
| D3 | KAS | `_project_mcp_servers`, the `gated_off` branch | A managed server whose `spec_gate` is closed | INFO | No |
| D4 | KAS | `_project_mcp_servers`, `NOT_RUN_INSECURE_URL` | A remote url that is not `https://` or loopback | notice | No; the entry is still declared, and KAS refuses it |
| D5 | KAS, Claude, Codex | `withdrawn_worker_stubs` in `acp/harness/kas.py` `session_extras`, `acp/client_mcp_array.py` `_resolve_session_mcp_servers` and `acp/runtime_session_setup.py` `_mirrored_session_mcp` (logged in `_drop_withdrawn_stubs`) | A gateway stub the later spec read drops, mutes or registry-governs | INFO | No |
| D6 | all | `mcp_gateway/session_servers.py` `pooled_session_servers`, `_registry_ceiling_exemptions` | The registry ceiling keeps a stub out of the pool | — | Not a drop on its own: the spec entry follows (D1, or D9-reg below) |
| D7 | all | `pooled_session_servers`, `is_unpoolable` | A credential vendor is never pooled | — | Not a drop: the spec entry runs |
| D8 | all | `mcp_gateway/mate_overlays.py` `worker_overlay_spec`, `_governed_stub` | The worker overlay cannot be verified, or a stub does not fit | WARNING in `worker_overlay_spec` | Not a drop on its own: the spec entry is projected |
| D9 | Claude, Codex | `acp/session_mcp.py` `acp_server_element` | No command and no url | DEBUG | No |
| D9-reg | Claude, Codex | `session_mcp_servers`, the registry removal (the control planes are put back right after, from `CONTROL_PLANE_SERVERS`) | The registry handling removes the entry | — | No |
| D9-mute | Claude, Codex | `session_mcp_servers`, the whole-server mute | A whole-server mute | — | No |
| D10 | Pi | `acp/harness/pi.py` `pi_mcp_handoff_payload`, `_PI_MCP_SERVER_NAME_RE` | Pi refuses the name | WARNING | No |
| D11 | Pi | `pi_mcp_handoff_payload`, `_pi_mcp_server_config` | Pi would read the transport, env or a header differently | WARNING | No |
| D12 | all | `acp/mcp_prune.py` `record_pruned`, called from `acp/runtime_session_create.py` `_finish_create_session`, `acp/runtime_session_load.py` `load_session` and `acp/pi_mcp_registration.py` `verify_registration` | Command not found, or dropped by the spec writer | yes | Yes: `failed` with a reason |
| D13 | all | `acp/mcp_mount_check.py` `run_mount_check` | A stub never connected | yes | Yes: `failed` |
| D14 | rebuild | `agent_materialization/mcp_sources.py` `_mute_withheld` | An unresolvable `secret://` value | — | Yes: `switched_off` and `secret_withheld` |
| D15 | KAS | `acp/kas_agents_session_hoist.py` `without_subagent_refused_servers` | `subagent:` sessions only | — | Not reachable for a bot's worker |
| D16 | worker kit | `mate_worker.py` `drop_partial_platform_servers` | A platform entry that is only an on/off switch | — | Not a drop: the gateway supplies it |
| D17 | dedicated client | `acp/client_mcp_array.py` `_pooled_mcp_servers` | A stub reserved for a name is missing at final assembly | — | No |
| D18 | Pi | `client_mcp_array.py` `_broker_only_spec_mounts` | A per-tool restriction Pi cannot carry withholds the whole server | — | No |

## Design

**The record.** A new bucket on `McpSessionReport`, `withheld: {server name: reason
code}`. Only Kiro Crew writes it, at a definite drop point. The reason codes are a
closed list: `registry`, `switched_off`, `feature_off`, `insecure_url`,
`stub_withdrawn`, `no_transport`, `name_refused`, `transport_refused`. It is bounded
like the other buckets, and an overflow is counted in `left_out`. It is in memory
only, like the rest of the report.

**What counts as a drop.** A candidate is recorded only when the name is in none of
the routes that could deliver it for this start. On KAS those routes are:

- the `customAgents` block, registry pointers included;
- the session-level array;
- the mcp.json servers KAS starts itself (`registry_files` in `harness/kas.py`
  `session_extras`; `fileServers` in `acp/kas_settings_mcp.py` `stamp_settings_mcp`).

A server that is skipped at one step and supplied by another is not withheld. That
covers a stub hand-over (the `stub_server_names` check in `_project_mcp_servers`), a restored control plane,
a registry pointer, and an accepted entry of the same name.

D4 is the one exception: its entry is still declared, but KAS refuses the url, so its
record is definite without this check.

The conditional registry notice (`NOT_RUN_REGISTRY_IF_GOVERNED`) never writes a record.

**When it is written.** Every drop point decides before `session/new`, while the
report begins after it (`begin_session`, from `acp/runtime_session_registry.py`
`_open_mcp_report` and `client_mcp_array.py` `_begin_session_report`), and `begin_session` clears every bucket. So the
candidates travel with the projection result, as `spec_dropped` does today, and are
written right after every `begin_session` that uses that projection:

- on create and on load;
- on each attempt of the dedicated client, where the carrier is read and never
  consumed, so a load that falls back to new keeps it;
- on a Pi republish of the same handoff.

A changed projection replaces the list. The carrier comes back from each
`session_extras` call and is never kept on a shared harness. Sub-agent target
projections get no carrier. When D2 and D5 both fire for one server, the code from
the spec read wins. D17 is recorded in `failed` with a restartable reason, not in
`withheld`, because the next start may supply the stub.

**Reader contract.**

- Read only a report that belongs to the worker's live session (the identity check
  `_drop_orphaned_mcp_report`).
- Skip a worker that owes a reload onto an updated spec
  (`crewmate_worker_reload.is_owed`), or whose provider has a re-inject pending
  (`_mcp_reinject_pending`, `acp/session_provider_mcp_reinject.py`).
- Host evidence wins. A withheld name that the host reports in any state (ready,
  connecting, failed, a status snapshot entry) leaves `withheld` when that frame is
  folded in. A KAS D1 record is not read until the report has heard from the host.
- A withheld name that is also in `reload_pending` is skipped.
- Names are matched by the exact string the carrier recorded, which is the string the
  array used.

All three surfaces read the record through `session_unusable`:

- The hand-off line uses the existing `dispatch.worker_unusable` sentence, with the
  reason in words.
- `find_capabilities` marks a worker row with the sessions and the reason.
- `request_capabilities` refuses with `not_loaded` and the reason, instead of
  `already_has`, only for a recorded server.

## Phases

**Phase 1, KAS only.** A bot's worker runs on KAS unless a pin says otherwise
(`mate_worker.crewmate_worker_backend`), and the report behind #48504 came from KAS. Phase 1 covers:

- the definite drops: D1 (its `continue` branch only), D2 (the scope mute), D3, D4
  and D5;
- the record, the write path and the reader contract above;
- the three readers.

**Phase 2: Claude, Codex, Pi.** D5 on the mirrored path, D9, D9-reg, D9-mute, D10,
D11, D17 and D18.

## Tests

- For each drop point in a phase: the reason code lands in `withheld` after
  `begin_session`, with a mutation that removes the write.
- A healthy server with no record is never called not loaded, whatever the other
  buckets hold.
- Pairs:
  - a conditional registry notice versus a real registry drop;
  - a registry pointer versus a withdrawn stub;
  - a load that falls back to new with a changed projection versus an unchanged one;
  - an ended worker versus its live replacement;
  - a re-inject pending versus not pending.

## Limits

- A drop point this document has not found still leaves no trace. That is then a bug
  at that point, fixed there, never inferred.
- The design only reports a registry decision. It never changes what the registry
  allows.
- The host's own drops stay host-side (`registry_dropped`, from status frames).
- Whether KAS runs a registry-listed mcp.json server on its own (the host side of the
  route union) is reasoned from `kas_settings_mcp.py`, not observed.

## Open questions

1. A new `withheld` bucket, or the existing `registry_dropped` and `states.disabled`?
   A policy withhold is not a failure a person can retry, and `failed` would make the
   MCP panel and `restart_to_load` say a new session helps. That is why this document
   proposes a new bucket. Reusing the existing states would add no field, but would
   mix Kiro Crew's decisions with the host's.
2. Who owns the shape of the session MCP report (`acp/mcp_session_report.py`)? A new
   bucket is a contract change for every reader: the MCP panel, `mcp_problems`, and
   `kas_registry_loopback`.
3. Claude Code may load a server from its own settings even after Kiro Crew withholds
   it on the mirrored path. Which `settingSources` the Claude adapter uses decides
   whether a mirrored D9-reg record can be definite.

## Review record

This design was reviewed twice before it was written up. The changes each review made
are in the sections above.

- A design pass found:
  - the conditional registry notice;
  - the stub hand-over;
  - D17 and D18;
  - the need to write after every reset.
- An attack found four blocking problems:
  - KAS can run a withheld server from mcp.json, which led to the route union;
  - a record could be read before the host reported, which led to "host evidence
    wins" and the KAS D1 wait;
  - a pending re-inject was not covered;
  - D4's entry is still declared, which led to its exception.
