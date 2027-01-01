---
title: Record each MCP server Kiro Crew withholds from a bot's worker session
summary: "Accepted 2026-12-08 by bolichen97 on #48612. Nothing built; it changes no code. Answers [#48504](https://github.com/kirodotdev/KiroCrew/issues/48504). Verified at `c6372abb8e`: a bot's capability surfaces (`mate_capability_catalog.worker_has`, `dispatch_summary`) read only the worker spec, and the KAS projection's withhold decisions (`kas_agents_mcp_servers.py` registry, scope mute, closed `spec_gate`, insecure url; withdrawn worker stubs) reach the session MCP report nowhere. Proposes a `withheld` bucket in `McpSessionReport` written at each definite drop point after `begin_session`, read by the three surfaces through `session_unusable`, which also starts reading the host's `registry_dropped` and `disabled` states; Phase 1 KAS, Phase 2 Claude, Codex, Pi. Replaces the absence-reading approach of [#48505](https://github.com/kirodotdev/KiroCrew/pull/48505)."
status: accepted
author: buluoray
created: 2026-12-07
last-audited: 2026-12-07
audited-at: c6372abb8e
doc-pr: null
implementation-prs: [48888, 50300]
tracking-issues: [48504, 48805, 48806]
supersedes: []
superseded-by: []
---

# RFC: Record each MCP server Kiro Crew withholds from a bot's worker session

**Status:** accepted 2026-12-08 by bolichen97 on #48612. Phase 1 (KAS) is merged into
main in #48888 (`0c4d8fb8a0`). Phase 2 is built in two pull requests: Claude and
Codex in #50300, then Pi. The whole-array withholds found on Claude while planning Phase 2
(D20, D21) are recorded by their own change, for
[#50268](https://github.com/kirodotdev/KiroCrew/issues/50268). It answers
[#48504](https://github.com/kirodotdev/KiroCrew/issues/48504). Every claim was checked at `origin/main` `c6372abb8e`;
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

The same three surfaces also start reading two facts the report already holds and
they ignore today: the host's own registry drop (`states.registry_dropped`) and a
switched-off server (`states.disabled`).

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
| D5 | KAS, Claude, Codex | `withdrawn_worker_stubs` (defined in `acp/harness/kas_spec_projection.py`) in `acp/harness/kas.py` `session_extras`, `acp/client_mcp_array.py` `_resolve_session_mcp_servers` and `acp/runtime_session_setup.py` `_mirrored_session_mcp` (logged in `_drop_withdrawn_stubs`) | A gateway stub the later spec read drops, mutes or registry-governs | INFO | No |
| D6 | all | `mcp_gateway/session_servers.py` `pooled_session_servers`, `_registry_ceiling_exemptions` | The registry ceiling keeps a stub out of the pool | — | Not a drop on its own: the spec entry follows (D1, or D9-reg below) |
| D7 | all | `pooled_session_servers`, `is_unpoolable` | A credential vendor is never pooled | — | Not a drop: the spec entry runs |
| D8 | all | `mcp_gateway/mate_overlays.py` `worker_overlay_spec`, `_governed_stub` | The worker overlay cannot be verified, or a stub does not fit | WARNING in `worker_overlay_spec` | Not a drop on its own: the spec entry is projected |
| D9 | Claude, Codex, Pi | `acp/session_mcp.py` `acp_server_element` | No command and no url | DEBUG | Yes: `no_transport` (Pi: `client_mcp_array.py` `_mirrorless_member_mounts`) |
| D9-reg | Claude, Codex | `session_mcp_servers`, the registry removal (the control planes are put back right after, from `CONTROL_PLANE_SERVERS`) | The registry handling removes the entry | — | No |
| D9-mute | Claude, Codex | `session_mcp_servers`, the whole-server mute | A whole-server mute | — | No |
| D10 | Pi | `acp/harness/pi.py` `pi_mcp_handoff_payload`, `_PI_MCP_SERVER_NAME_RE` | Pi refuses the name | WARNING | Yes: `name_refused`, which the wire array does not cancel (`PiLaunch.resolve_spawn` `_pi_mcp_refused`) |
| D11 | Pi | `pi_mcp_handoff_payload`, `_pi_mcp_server_config` | Pi would read the transport, env or a header differently | WARNING | Yes: `transport_refused`, likewise |
| D12 | all | `acp/mcp_prune.py` `record_pruned`, called from `acp/runtime_session_create.py` `_finish_create_session`, `acp/runtime_session_load.py` `load_session` and `acp/pi_mcp_registration.py` `verify_registration` | Command not found, or dropped by the spec writer | yes | Yes: `failed` with a reason |
| D13 | all | `acp/mcp_mount_check.py` `run_mount_check` | A stub never connected | yes | Yes: `failed` |
| D14 | rebuild | `agent_materialization/mcp_sources.py` `_mute_withheld` | An unresolvable `secret://` value | — | Yes: `switched_off` and `secret_withheld` |
| D15 | KAS | `acp/kas_agents_session_hoist.py` `without_subagent_refused_servers` | `subagent:` sessions only | — | Not reachable for a bot's worker |
| D16 | worker kit | `mate_worker.py` `drop_partial_platform_servers` | A platform entry that is only an on/off switch | — | Not a drop: the gateway supplies it |
| D17 | dedicated client | `acp/client_mcp_array.py` `_pooled_mcp_servers` | A stub reserved for a name is missing at final assembly | — | Yes: `failed` with a reason that says a new session helps (`mcp_prune.stub_lost_dropped`) |
| D18 | Pi | `client_mcp_array.py` `_broker_only_spec_mounts` | A per-tool restriction Pi cannot carry withholds the whole server | — | Yes: `tool_limit` (`_mirrorless_member_mounts`), for the spec entry and for the pooled stub it gave way to |
| D19 | Codex | `providers/mirrors/codex.py` `codex_projection`, `codex_withheld_servers` | A per-tool restriction codex has no deny channel for withholds the whole server | WARNING | No |
| D20 | Claude | `providers/mirrors/claude_code.py` `session_projection`, `not permission_surface_owned` | Crew does not govern the session's `.claude/settings.local.json`: the whole array is withheld | WARNING | Yes (#50268): each server the array would carry, `settings_ungoverned` |
| D21 | Claude worker | `client_mcp_array.py` `_resolve_session_mcp_servers` `_worker_settings_lag`, and its twin in `runtime_session_setup.py` `_mirrored_session_mcp` | The worker's seeded deny rules lag its spec: the whole array is withheld | WARNING | Yes (#50268): `failed` with a reason that says a new session helps |

## Design

**The record.** A new bucket on `McpSessionReport`, `withheld: {server name: reason
code}`. Only Kiro Crew writes it, at a definite drop point. The reason codes are a
closed list: `registry`, `switched_off`, `feature_off`, `insecure_url`,
`stub_withdrawn`, `no_transport`, `name_refused`, `transport_refused`, `tool_limit`
(D18, D19: a switched-off tool withholds the whole server), `settings_ungoverned`
(D20: Crew does not govern the settings file, so no server of the array is handed).
It is bounded
like the other buckets, and an overflow is counted in `withheld_omitted`, never in
`left_out`. It is in memory
only, like the rest of the report.

It is a key of `payload()` only, not a state of `not_ready()`. A new state would reach
readers that do not know it: the MCP panel and loading bar skip an unknown state
(`website/src/lib/mcpSessionReport.ts` `NOT_READY_ORDER`), so the server would drop
out of every row; the `[MCP SERVERS]` turn block skips it
(`context_assembly/mcp_servers.py` `_STATE_LABELS`); and `mcp_server_wait` has no
text for it (`mcp_tools/control_parts/mcp_wait.py` `_SETTLED_TEXT`), so the worker
would wait out the timeout. Those readers learn `withheld` in a later change.

**What counts as a drop.** A candidate is recorded only when the name is in none of
the routes that could deliver it for this start. On KAS those routes are:

- the `customAgents` block, registry pointers included;
- the session-level array;
- the mcp.json servers KAS starts itself (`registry_files` in `harness/kas.py`
  `session_extras`; `fileServers` in `acp/kas_settings_mcp.py` `stamp_settings_mcp`).
  In registry mode only `registry_files` counts: those are the mcp.json entries
  marked `"type": "registry"` and switched on (`registry_out`). The host drops an
  unmarked mcp.json entry under a registry, the same symmetric filter
  `_project_mcp_servers` describes, so an unmarked copy of a server in mcp.json
  must not cancel its D1 record.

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
`withheld`, because the next start may supply the stub. D21 is recorded the same way,
because the next start writes the worker's settings again from its spec.

**Reader contract.**

- Read only a report that belongs to the worker's live session (the identity check
  `_drop_orphaned_mcp_report`, `dashboard/state_parts/slots_frame.py`).
- Skip a worker that owes a reload onto an updated spec
  (`dashboard/crewmate_worker_reload.py` `is_owed`), or whose provider has a re-inject pending
  (`_mcp_reinject_pending`, `acp/session_provider_mcp_reinject.py`).
- Host evidence wins. A withheld name that the host reports in any state (ready,
  connecting, failed, a status snapshot entry) leaves `withheld` when that frame is
  folded in. A KAS D1 record is not read until the report has heard from the host.
  On Codex, and for a bot's worker on Claude, a registry record does not wait:
  nothing but the session array can start the server there (open question 3), and
  the host may send no status frame at all. Any other Claude session still waits,
  because Claude Code may load a same-named server from its own settings.
- A withheld name that is also in `reload_pending` is skipped.
- Names are matched by the exact string the carrier recorded, which is the string the
  array used.

**Amended 2026-12-08 on #48888: the spec answers first.** A pod run of Phase 1 showed
that a report-only reader misses the case it exists for. A worker's report does not
exist when `session_create` answers. It is dropped by the identity check above while a
send starts the worker's next session, and it is gone once the bot closes its worker.
In those windows the hand-off line and `find_capabilities` listed a switched-off server
as the worker's own. A scope mute and a closed feature gate are decided from the
worker's spec and the gateway's config before any session starts, and no delivery
route undoes them. So all three surfaces now read those two from the spec first,
through the start's own rule (`harness/kas_spec_projection.py` `spec_withheld`, over
`kas_agents_mcp_servers.spec_withheld_codes`, pinned against the projection's
`dropped_out`; `mate_capability_catalog.spec_unusable`, filed under the key
`worker kit`). The live report stays the second source, for what depends on the
route a start takes or only a start learns: a registry drop (a marked mcp.json server
KAS starts itself, an engine that takes registry pointers), a refused url (a start
bridges an http url that carries headers), a withdrawn stub, failed to start, waiting
for authorization and the host's own drops. The reader contract below applies to that
second source.

All three surfaces read the record through `session_unusable`. Today that function
reads only the payload's `failed`, `awaiting_auth` and `no_tools`. It also starts
reading `states.registry_dropped` (the host's registry drop, already in the report
from status frames) and `states.disabled`. Without that, a server the host's
registry dropped is still listed as the worker's own.

- The hand-off line uses the existing `dispatch.worker_unusable` sentence, with the
  reason in words.
- `find_capabilities` marks a worker row with the sessions and the reason.
- `request_capabilities` refuses with `not_loaded` and the reason, instead of
  `already_has`, only for a recorded server.

The reason in words, by code:

| Code | Words |
|---|---|
| `registry`, host `registry_dropped` | kept out by your MCP registry |
| `switched_off` | switched off in an MCP config |
| `insecure_url` | its url is not https |
| `stub_withdrawn` | removed by the worker's latest settings |
| `feature_off` | its feature is off |
| `no_transport` | it has no command or url |
| `tool_limit` | one of its tools is switched off, and this harness cannot switch off one tool |
| `name_refused` | pi refuses its name (letters, digits, - and _ only) |
| `transport_refused` | pi rejects an sse url, and would expand a ${...} or a leading ! in its env or headers |
| `settings_ungoverned` | the worker's folder has a .claude/settings.local.json Kiro Crew does not govern; a new session in another folder gets it |
| host or owner `disabled` | switched off |

The `request_capabilities` sentence: "{server} is in your worker's kit, but its
session did not get it ({how}). Asking for it again changes nothing. Tell the user
why, and the fix." Where the fix is a place, the bot gives a link: `/mcp`, or the
enterprise MCP governance guide for a registry code.

## Phases

**Phase 1, KAS only.** A bot's worker runs on KAS unless a pin says otherwise
(`mate_worker.crewmate_worker_backend`), and the report behind #48504 came from KAS. Phase 1 covers:

- the definite drops: D1 (its `continue` branch only), D2 (the scope mute), D3, D4
  and D5;
- the record (a payload key only), the write path with the registry-mode route
  union, and the reader contract above;
- the three readers, with `session_unusable` also reading `states.registry_dropped`
  and `states.disabled`.

The MCP panel, the `[MCP SERVERS]` turn block and `mcp_server_wait` are unchanged in
Phase 1.

**Phase 2: Claude, Codex, Pi.** D5 on the mirrored path, D9, D9-reg, D9-mute, D10,
D11, D17, D18 and D19, in two pull requests that each merge alone:

- Claude and Codex: D5 on the mirrored path, D9, D9-reg, D9-mute and D19, on the
  per-session client and on the shared runtime, and the spec-first reading for a bot
  whose workers run there (`session_mcp_withheld.spec_withheld`).
- Pi: D9, D10, D11, D17 and D18. Pi is handed its servers in a handoff file while the
  wire array still names them, so `name_refused` and `transport_refused` must not be
  cancelled by the array (`configured`).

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
  - (amended) no worker yet, a worker between sessions and a closed worker, all
    answered from the spec, versus a server that only fails at start, answered
    from the live report;
  - a re-inject pending versus not pending;
  - in registry mode, an unmarked mcp.json copy of a withheld server (still recorded)
    versus a marked, switched-on one (not recorded).
- A server the host's status frame lists as registry-dropped, or as disabled, is not
  listed as the worker's own on any of the three surfaces.

## Limits

- A drop point this document has not found still leaves no trace. That is then a bug
  at that point, fixed there, never inferred.
- The design only reports a registry decision. It never changes what the registry
  allows.
- The host's own drops stay host-side (`registry_dropped`, from status frames). The
  bot now reads them, but Kiro Crew does not write them.
- Whether KAS runs a registry-listed mcp.json server on its own (the host side of the
  route union), and whether its status frame lists an unmarked mcp.json entry it
  drops, are reasoned from `kas_settings_mcp.py`, not observed.
- Two reasons have no place to link to:
  - `/mcp` has no link that opens one server's row
    ([#48805](https://github.com/kirodotdev/KiroCrew/issues/48805));
  - nothing maps a closed `spec_gate` to the Settings row that opens it
    ([#48806](https://github.com/kirodotdev/KiroCrew/issues/48806)).
- In registry mode the edition's own stub-roster servers are withheld from every KAS
  session, main chat and bot workers alike. Only Crew's control plane is exempt
  (`mcp_gateway/session_servers.py` `_registry_ceiling_exemptions`), and the
  projection withholds every entry Crew did not author (`_project_mcp_servers`).
  This RFC records that decision; whether an edition server should be marked so a
  catalog can list it is a separate question for the maintainers.

## Open questions

1. *Answered.* A new `withheld` payload key, not an existing bucket:
   - `failed` would make `restart_to_load` say a new session helps;
   - `registry_dropped` is the host's list, and each status frame replaces it whole
     (`McpSessionReport.fold_frame`), so a Crew record there is erased by the first
     frame;
   - `states.disabled` would tell the user to switch on a server that is on.
2. *Answered.* Who reads the report today:
   - the MCP panel and loading bar, the `[MCP SERVERS]` turn block, `mcp_server_wait`,
     `mcp_problems.session_mcp_states`, and `given_up` / `still_starting`, which all
     read `not_ready()` keys;
   - `kas_registry_loopback`, which reads only `not_ready()["failed"]`;
   - `connections/mint.py`, `mint_kas.py`, `warm.py` and `providers/acp.py`, which
     read only `ready`, `failed` or `failures` from `payload()`.

   A payload key breaks none of them. A new `not_ready()` state would break the first
   group until each learns it, so Phase 1 adds only the payload key.
3. *Answered.* Claude Code cannot load a withheld server from its own settings for a
   bot's worker: the worker session gets `strictMcpConfig`
   (`client_claude_session.py`). Codex gets `enabled = false` for every server of its
   own config (`acp/harness/codex.py`). So a mirrored D9-reg record is definite.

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
