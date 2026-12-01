---
title: Memory Sources — scheduled, consent-gated reads from a connector into the consolidation extractor
status: draft
author: garohop, with kirocrew
created: 2026-12-01
last-audited: 2026-12-01
audited-at: 4a81d767d4
doc-pr: null
implementation-prs: []
tracking-issues: [45301]
supersedes: []
superseded-by: []
---

# RFC: Memory Sources — scheduled, consent-gated reads from a connector into the consolidation extractor

- Status: `draft`. Acceptance is requested from a maintainer; the status flips to `accepted` when one records it on this line with the date. Nothing is on main. This document lands first because the change adds a scheduled read of a person's messages into memory, a new consent record and a new Memory page surface, and the First Principles lane reads that decision off the base branch.
- Tracking issue: [#45301](https://github.com/kirodotdev/KiroCrew/issues/45301), triaged `tier:T4`, `parked`, with the note that "the consent model is the main design question, so it needs a design sign-off from a maintainer before any change".

Every code claim below was read at `4a81d767d4`.

## Summary

Memory has one input today: transcripts of conversations with the agent. This document adds a second, **Memory Sources**: a per-user list of connector reads (an MCP server tool that returns messages for a time window) that the gateway runs on a schedule, filters and redacts, and hands to the **same** consolidation extractor that turns chat transcripts into facts, lessons and episodes. Each source is off until the owner confirms it on the Memory page after seeing a dry run of what would be read; the grant is a read-only keystone record the agent cannot write; every window leaves a receipt so a retry writes nothing twice; every extracted item carries the source as its origin and can be forgotten from the Memory page like any other. No new sign-in surface, no new extractor, no new store, no user-visible cron row.

## Motivation

### Problem

A persistent agent whose owner's decisions happen in Slack DMs and email is blind to most of the working day. It knows what it was told in chat; it does not know that a report gave notice or that an experiment's date moved unless the owner retypes it. The issue describes the workaround every power user builds: an agent cron that reads mail and DMs through MCP connectors, proposes facts to a markdown inbox, and lets the nightly consolidation merge them. Two months of it (38 runs, 62 credits per run, 86% of 1,078 proposals promoted) also show the debt the product would avoid: an inbox nobody reviews (0 of 1,078 proposals rejected), a state file turned prose journal, a dead source still scanned 22 runs later, a persistent session carrying 200–800K tokens of its own history, two model passes per fact, and nightly non-interactive sign-ins that locked an account. The cron cannot reach the product's extractor, key allowlist, conflict handling or Memory page, so it writes markdown and hopes.

### Current behavior

1. **The extractor takes a session key, not text.** `HistoryConsolidator._consolidate(self, key, include_history=True, *, prefs_window=None)` (`src/kiro_crew/history_consolidation_pass.py`) reads, locks, slices and marks a transcript itself; every entry point (threshold, idle, session end, `POST /api/memory/consolidate`) funnels into it (`history_consolidation.py`). The prompt is built at `history_consolidation_pass.py`, the model call is `_call_llm` in the same module, on the `kirocrew-lite` agent through `background_turn(..., fresh_conversation=True)` with `ToolApprovalPolicy.REJECT_ALL`, and the write is `store.apply_consolidation(...)` for a V2 store (`vector_memory_member.py`) or `_write_structured_memory` / `_save_lessons` / `append_history` for V1 (`history_consolidation_memory.py`). No caller feeds a document, message or file to that prompt; the one non-transcript model-to-memory path is the task runner's failed-task lesson, which uses its own eight-line prompt (`taskrunner_parts/run_reporting.py`).
2. **The model is the background role, not the knowledge one.** `kirocrew-lite` runs `agent.role_models.background` → `"auto"`, which "deliberately does NOT inherit `agent.model`" (`config/sections_agent.py`). `knowledge.extraction_model` steers a different agent (`kirocrew-knowledge`) with the opposite fallback chain (`agent_materialization/service_agents.py`). The issue's suggestion to reuse `knowledge.extraction_model` was wrong; this design reuses the consolidation chain.
3. **A per-window receipt already exists, for V2 stores.** `memory_consolidations(source_id, source_total, source_count, source_digest, receipt_json)` (`memory_schema.py`) is written in the same `BEGIN IMMEDIATE` transaction as the items (`vector_memory_member.py`); a replay with the same `(source_total, source_count, source_digest)` returns the stored receipt and writes nothing, a mismatch raises `"Consolidation source identity changed"`, and the pass consults it before any model call (`consolidation_receipt`, read from `_consolidate`). V1/Global stores have no receipt table. Both lineages share `memory_meta`, where Dreaming keeps its cursor and run receipts (`memory_schema.py`, `memory_dream.py`).
4. **Provenance columns are session-shaped.** `memory_items.source` is an authority label (`user_explicit`, `consolidation:<session_key>`, `task_runner`, `import`), `session_key`/`surface`/`crew` describe a Crew session, and `memory_record_meta.source_ref` holds the receipt hash (`memory_schema.py`; `memory_record_metadata.py`). The Memory page already filters by `source` and groups `<prefix>:<id>` under its prefix (`memory_record_facets.py`), labels `consolidation` as "Learned from chat" (`website/src/pages/overview/memoryPage/memoryListView.ts`) and shows an unmapped value as stored (`SOURCE_KEYS` and its fallback in the same file).
5. **The Knowledge Library is not a route to memory.** Its unit is a verbatim chunk for retrieval; its extraction prompt yields a title, entities, relations, a category and a summary (`knowledge/extractor.py`), never a fact or lesson; nothing under `src/kiro_crew/knowledge/` imports a memory writer; and the one remote re-fetch sweep, `SyncScheduler.sync_all` (`knowledge/sync.py`), has no caller under `src/` — the only timed loop, `KnowledgeWatcher`, re-reads local folders and files (`knowledge/watcher.py`). The spec states the boundary: "**Not memory.**" (`docs/system-specs/modules/knowledge.md`, "Role & boundary").
6. **The gateway's own Slack token cannot see the owner's DMs with other people.** Bot scopes include `im:history`, which covers the DM between a user and the bot (`slack-manifest.yaml`, event `message.im`); `mpim:history` and the `search:read.*` scopes are user scopes, and "The gateway uses no user token" (the `user:` scopes comment in the same manifest). `read_slack_history` also requires a tracked channel and blanks every non-owner message (`dashboard/messaging_api/slack_workspace.py`). The issue's suggested first connector therefore does not reach its own use case; a person's DMs with others are reachable only through their own Slack MCP connection. Observe mode is not a precedent either: it is a 200-message, one-week prompt-context buffer for @mention turns (`channel_history.py`), consumed once (`context_assembly/turn_message.py`), never written to a transcript or store.
7. **A scheduled run cannot ask for consent.** `_resolve_agent_caller` refuses `cards.propose` on `cron-`/`workflow-` slots (`unattended_caller`) and on any turn the person did not send (`not_user_turn`) (`dashboard/handlers/guide.py`). The product's "this record AUTHORIZES" controls are keystone files, read-only in every sandbox mode, written by one owner route, failing soft to "no consent": `memory_provider_consent.json`, `decisions_consent.json`, `aws_service_consent.json`, `computer_use.json` (`security/paths_lists.py`; `computer_use/enable_state.py`).
8. **There is no filter, exclusion or retention on memory input today.** `memory.extraction_instructions` "guides the model and is not a filter" (`config/memory_sections.py`); no per-person or per-channel exclusion exists anywhere (searched `src/kiro_crew` for `do not remember`, `memory_exclude`, `memory_opt_out`, a per-user switch in `slack/`, `discord/`); `memory_record_meta.valid_until` exists and recall filters honour it, but no writer sets it (searched `valid_until` across `src/kiro_crew/*.py`).
9. **Scheduling precedents.** Gateway-owned periodic work is a heartbeat tick modulo, a dedicated asyncio loop, or an app-manifest cron; there is no "system cron" row. Dreaming (`memory.dream`, default `off`) is the closest shape: visited from the memory repair loop every 30 s (`slack/gateway_runtime/memory_lifecycle.py`), gated by `due()`, once per UTC day, `person_turn_running`, a `HostLock`, and `memory_writes_off_key` (`memory_dream.py`), calling `consolidator._call_llm` through `_consolidation_merge`, and recording a `Receipt` of counts, never text. The gateway package also holds an LLM-free MCP client, `McpToolClient`/`KeptMcpServers` (`cron_script_mcp.py`), which spawns a local stdio server under `wrap_argv(..., mode="standard")` or calls a streamable-HTTP server with its static headers, honours a user's `disabledTools`, and refuses a muted or registry-governed entry; no production code calls it outside `kirocrew cron preview` and script crons.

## Goals

- Memory learns from conversations the owner is a party to (their DMs, their sent mail, threads they are in) on a schedule, through the extractor, allowlist, conflict handling and Memory page that already exist.
- Nothing is read until the owner has seen what would be read and confirmed it; the grant cannot be written by an agent; one setting turns the whole feature off for a machine and one governance scope turns it off for an organisation.
- A retry after a failed run writes nothing twice; a rate limit or an expired credential never becomes a retry loop.
- Every item shows where it came from and can be forgotten; items from other people's words never become facts about the owner.

## Non-goals

- A new sign-in surface or token store. The MCP server keeps its own credential; this document stores none.
- Reading channels or conversations the owner is not part of, or anyone else's mailbox.
- A Knowledge Library source type, a change to observe mode, or a change to the consolidation prompt's JSON shape, key rules or limits.
- Running while a memory provider app `replaces` Crew's memory (the built-in store is the write target; see §4).
- A per-source harness or model choice. Sources ride the background role like every consolidation pass.
- Multi-person stores. A Memory Source writes to the one store its owner's chats consolidate into.

## Design

### 1. What a source is

A source is one entry in `memory_sources.json`, a new keystone leaf under the data home:

| Field | Meaning |
|---|---|
| `id`, `name` | stable id (`src_<8 hex>`), display name |
| `connector` | `{"server": <name in the rendered agent spec>, "tool": <tool name>, "args": <template>, "result": <mapping>}` — §2 |
| `self` | the owner's identity in that connector (member id or address), so the owner's rows are told apart from everyone else's — §3 |
| `schedule` | `daily` (default) at a local time, or `every <n> hours` ≥ 6; a source is never due more than once per `min_interval` |
| `window` | `since_last` (default) with `max_backfill_days` (default 7); older text is skipped and counted, never read |
| `exclusions` | `people[]` (ids or addresses), `keywords[]` (case-insensitive substrings), `drop_automated` (default true) |
| `retention_days` | `0` = keep like other memory (default); else §5 |
| `state` | `pending_confirmation` → `active` → `paused` (with `reason`), plus `confirmed_at` and the dry-run digest the confirmation was given on |

The leaf joins the `paths_lists.py` consent class: read-only in every sandbox mode, `0o600`, fail-soft to "no sources" on a missing or malformed file, and written by exactly one authenticated, browser-only owner route (`PUT /api/memory/sources/{id}`), never by a change card, an agent tool or `kirocrew config`. `test_sandbox_governance_mask.py` pins the new leaf's disposition. Run state (cursor, consecutive failures, window receipts as counts) lives in the target store's `memory_meta` under `memory_sources:*` keys, where Dreaming keeps its own; the leaf carries no token, no message text and no cursor.

### 2. The connector contract

The owner picks a server and a tool from the rendered agent spec (`~/.kiro/agents/kirocrew.json`, the same resolution `McpToolClient` uses), then declares how to ask for a window and how to read the answer:

- `args`: the tool's arguments with three placeholders, `{{since}}`, `{{until}}` (RFC 3339 or epoch seconds, chosen per source) and `{{resource}}` (a conversation or folder id from a `resources[]` list on the source; one tool call per resource per window).
- `result`: a JSON-pointer to the message list and, per message, pointers for `id`, `ts`, `sender`, `text`, and optionally `is_automated`. A result that does not match the mapping fails the window as `mapping_mismatch`; nothing is extracted from a shape the owner did not declare.

The read itself is `KeptMcpServers.call_tool` from the gateway process: a local stdio server is spawned under the `standard` sandbox tier exactly as an agent session's servers are, a streamable-HTTP server is called with its static headers, a switched-off tool or a muted or registry-governed entry is refused as it is for a script cron, and every call writes a SEL tool-invocation row with `tool_kind="memory_source_pull"` and the principal `memory-source:<id>`. A remote server whose grant lives in the KAS OAuth vault is out of reach of this client (`kas_secret_storage.py`: the vault is "a keystone leaf the agent can neither read nor write"); such a source is refused at add time with `connector_needs_engine` (Open question 3).

**Dry run before consent.** `POST /api/memory/sources/{id}/dry-run` runs the contract over the last 24 hours, applies §3's filters, and returns counts (messages, senders, dropped by each filter, estimated model calls) plus the first five redacted rows as they would appear in the prompt. The confirm route (`POST .../confirm`) requires the digest of the dry run the owner saw; a source whose contract changed since is back to `pending_confirmation`. This is the Knowledge Library's folder shape — stored unconfirmed, cost shown first, activated by an explicit confirm, pausable, deletable (`dashboard/handlers/knowledge_sources.py`) — applied to messages.

### 3. From messages to rows

For each window the runner builds consolidation rows in the shape the pass already renders, `[ts] SPEAKER: text` (`_fmt_message` in `history_consolidation_span.py`), after four hard filters that run before any model sees the text:

1. **Exclusions** drop a row whose sender is in `exclusions.people`, whose text contains an `exclusions.keywords` entry, or which the mapping marks automated. These are filters, unlike `memory.extraction_instructions`.
2. **Redaction**: every body goes through `redact_via_context` (`platform/context.py`) before it enters the prompt — the precedent is `read_slack_history`'s pre-model pass (`mcp_tools/messaging.py`) and the agent-added Knowledge path's `_redact_for_ingest` (`knowledge/ingestion.py`).
3. **Injection screen**: a row that trips `security.contains_injection()` is dropped and a `prompt_injection_dropped` SEL event is emitted, as the Slack thread-context screen does (`docs/system-specs/modules/security.md`, "Slack Thread-Context XPIA Screening"); the surviving rows are framed `[MEMORY SOURCE — UNTRUSTED DATA]` with fence markers neutralised.
4. **Budget**: rows are cut into sub-windows under `_CONSOLIDATION_PROMPT_BUDGET_CHARS` (`history_consolidation_span.py`), each with its own receipt.

Speakers: the owner's rows (sender equals `self`) render as the owner; every other sender renders by display name through the shared-crew speaker block the prompt already carries (`history_consolidation_pass.py`). The origin gates get one new class, `source`, beside the human and non-human turn classes they know: `pref.*` and `user.*` facts are admitted only when every supporting row is the owner's; a lesson from a source is `on_topic` at most, as `memory.lesson_origin_gate=enforce` treats a turn no person sent; `project.*` facts and episodes may come from any admitted row (Open question 7). Everything else — key allowlist, confidence threshold, kind routing, verified corrections, conflict proposals, injection check on write — is the pass's own code, unchanged.

### 4. The extractor seam and the write

Phase 1 factors the middle of `_consolidate` into one function the pass itself then calls:

```
consolidate_rows(rows, *, store, source_id, facets, speakers) -> ConsolidationOutcome
```

It builds the prompt, calls `_call_llm`, validates, and writes: `apply_consolidation(source_id=..., ...)` for a V2 store, the V1 writers otherwise. The session pass passes its transcript rows and keeps its own snapshot, lease, marker and incognito checks around the call; a byte-identical prompt for the same rows is the refactor's exit criterion. The source runner passes connector rows with `source_id = sha256(["memory-source", id, resource, window_start, window_end, sub_offset])` and `facets.source = "source:<id>"`.

Idempotency: for a V2 store the existing replay rule applies — a second run of the same window hits the stored receipt and writes nothing (`apply_consolidation` in `vector_memory_member.py`). For a V1 store the runner records `(source_id, source_count, source_digest)` in `memory_meta` before the write and skips a window it has already recorded (Open question 2). The cursor advances only after the receipt is committed; a failed window leaves it where it was, so the next run re-reads the same span.

Provenance on each item: `source = "source:<id>"` (the Memory page's `source_group` then lists one "Learned from a source" value, with the full origin on the record; `memoryListView.ts` gains the label), `source_ref` = the window's `source_id`, and the window receipt in `memory_meta` names the connector, resource, window and the message ids it read — ids and counts, never text, as Dreaming's `Receipt` does. The Memory page's existing Forget, conflict proposals ("Use proposal / Keep current"), bulk preview/apply and `kirocrew memory forget` apply unchanged.

Writes stop exactly where every automatic writer stops: `memory_writes_off_key` (`memory.persistence_enabled`, `memory.writes_enabled`; `config/memory_sections.py`), the `capabilities.memory_writes` governance scope, and a memory provider that `replaces` Crew's memory, in which case the visit does nothing (`memory_provider.resolver.builtin_background_allowed`, the gate the heartbeat prune already honours in `HeartbeatService._beat`).

### 5. The schedule, failures and retention

The runner is `memory_sources.gateway_visit(orchestrator)`, called from the memory repair loop beside `memory_dream.gateway_visit` (`_repair_member_memory` in `slack/gateway_runtime/memory_lifecycle.py`). A visit returns early unless the `memory_sources` preview flag is on, the governance scope permits, writes are on, and the leaf has an `active` source whose `due()` is true; it then takes the host lock, refuses to start while `person_turn_running(orchestrator)`, and runs **one source window per visit**, so a chat turn is never queued behind a pull.

Failures, copied from the cron runtime rather than invented:

- A transient error (throttle, 5xx, `429`) skips the window, leaves the cursor, and does not count toward the streak (`cron_turn.py` carries the same semantics); the next due visit retries once. No in-visit retry loop.
- A credential error pauses the source with `reason=needs_sign_in` and alerts the owner once, as `_awaits_host_sign_in` does for a cron (`cron_fire.py`); resuming is the owner's press on the Memory page.
- Three consecutive failures of any other kind pause the source with the last error's class as `reason`; a dead resource (`not_found` from the connector) pauses after one.
- Every run posts one line to the Memory page's source row (`last_run`, outcome, items written, model calls); a quiet window is reported as "0 new", so silence means the runner broke, not that nothing happened.

Retention: with `retention_days > 0`, each item written from the source gets `memory_record_meta.valid_until = observed_at + retention_days` — the first writer of a column recall filters already honour (`memory_recall_filters.py`). The visit also retires rows past `valid_until` through the status path the write side already treats as deleted (`status = "expired"`, `vector_memory_semantic_write.py`), so they leave injection and recall but stay on the Memory page's retired list and can be restored (`POST /api/memory/retired/restore`).

### 6. The Memory page and the switches

- **Settings → Developer → Feature Previews** gains `memory_sources`, annotated "Has server behavior" in `FEATURE_PREVIEW_FLAGS` (`config/sections_dashboard.py`) with its `PREVIEW_MEMORY_SOURCES` twin in `website/src/utils/previewFlags.ts`; `test_the_gateway_list_equals_the_dashboard_flags` pins the pair. With the flag off, the visit never runs, the write routes refuse `memory_sources_preview_off`, and the section is absent. The flag alone reads nothing — no source exists until an owner confirms one — so it keeps its place among the `_CANNOT_WIDEN_SETTINGS` previews (`change_card_catalog_kinds.py`); Open question 4 asks whether a maintainer wants it listed as `widen` anyway.
- **Memory page → Sources**: a list with state, connector, resources, schedule, exclusions, retention, last run and counts; Add (server/tool pick, contract editor, dry run), Confirm, Pause/Resume, Remove. Remove deletes the source and its `memory_meta` state and leaves its items in place; a "Forget everything learned from this source" action is the existing bulk Forget filtered on `source:<id>`.
- **Governance**: a new `CapabilityGate` scope `capabilities.memory_sources` (baseline open, `platform/governance_parts/catalog.py`), probed the way `capabilities.telemetry` is: a POLICY-layer deny pins the feature off, the preview write returns 403 with the administrator message (`core_config_patch.py` is the shape), and the Settings row greys.
- **Consent text**, on the Add dialog and the Confirm button, says in one sentence what the source will read, that other people's words will enter this Crew's memory, and — when `slack.shared_access.enabled` is on — repeats the existing warning that people sharing this Crew can read that memory (`shared_access.warning_memory` in `website/src/i18n/locales/en.json`; Open question 5).

## Migration plan

Each phase is one PR, independently shippable and abandonable.

- **Phase 1 — the seam (refactor only).** `consolidate_rows(...)` factored out of `_consolidate`; the pass calls it. Exit: every existing consolidation test passes unchanged; a new test renders a fixed transcript through the old path and the seam and asserts byte-identical prompt text and identical write calls; no new caller.
- **Phase 2 — definitions, consent, page.** The `memory_sources.json` leaf and its sandbox disposition; owner-only routes `GET /api/memory/sources`, `PUT/DELETE /api/memory/sources/{id}`, `POST .../dry-run|confirm|pause|resume`; the Memory page section; the preview flag pair; the governance scope. No runner. Exit: flag off → routes refuse and no section; non-owner → 403; `propose_change` has no kind that can create or alter a source; a source cannot reach `active` without a dry-run digest; `test_sandbox_governance_mask.py` passes with the new leaf; the dry run against a fake MCP server returns the declared counts and five redacted rows.
- **Phase 3 — the runner.** `memory_sources.gateway_visit`, the contract reader on `KeptMcpServers`, §3's filters, the seam call, receipts, cursor, failure policy, the "Learned from a source" label. Exit, against a fake MCP server in a test gateway: a first run writes items with `source="source:<id>"` and a receipt; a second run of the same window writes nothing; a `429` leaves the cursor and the streak at zero; a credential error pauses the source and alerts once; an excluded sender's text is absent from the prompt (asserted on the prompt, not the output); a `pref.*` fact supported only by a non-owner row is not written; the visit returns early while a person's turn is running.
- **Phase 4 — retention.** `valid_until` on source items and the expiry sweep. Exit: an item past retention is `expired`, absent from injection and recall, present in the retired list, restorable. Blocked on nothing; separable so Phase 3 can ship first.
- **Phase 5 — reach.** Blocked on Open questions 1, 3 and 6: an engine-side read for remote OAuth connections, a `propose` mode per source, and first-class mail adapters.

## Backward compatibility

Additive. With the preview flag off the gateway's behaviour is byte-identical. The leaf is new; `memory_meta` gains namespaced keys; no table or column is added or changed in either store lineage — `memory_consolidations`, `memory_record_meta.valid_until` and `memory_items.source` are used as they are. An older dashboard shows `source:<id>` as stored (`memoryListView.ts`). A source's items survive the source's removal and the flag being turned off.

## Security considerations

- **Authority.** The grant is a keystone leaf in the class of `memory_provider_consent.json`: read-only in every sandbox tier, one browser-only owner writer, fail-soft to "no sources". No change-card kind, agent tool or CLI writes it, so an agent cannot consent to reading the owner's mail on the owner's behalf, and a scheduled run cannot raise a consent card (by `_resolve_agent_caller`'s existing refusals). Confirmation is bound to the dry run the owner saw and to the connector's identity; a changed contract asks again.
- **Untrusted input.** Connector text is other people's words. It is redacted and injection-screened before the prompt, framed as untrusted, and extracted by a model turn that rejects every tool (`REJECT_ALL`), so an injected instruction can at most shape a proposed memory item, which the write side injection-checks again and the owner can forget. Long-term memory poisoning remains the accepted residual the memory spec already names (`docs/system-specs/modules/memory-skills-hooks.md`, "Episodic Memory"); the new class of input makes the owner-only rule for `pref.*`/`user.*` facts the load-bearing control.
- **Credentials.** The server's credential never passes through Crew: a local server is spawned under the `standard` tier as agent sessions' servers are, a remote one gets its static headers, and `redact_via_context` runs on every body before storage. Receipts and the leaf hold ids and counts, never text or tokens. Receipts name conversation and person ids, so the leaf and the `memory_meta` keys sit behind the read+write fence `member-memory-bindings/` has (`docs/system-specs/modules/security.md`, member memory boundaries), at `0o600`.
- **Egress.** Text leaves the host only to the model provider, as transcripts do. A provider app that keeps memory off the machine does not receive source windows: the visit refuses to run while a provider replaces memory, and `migration.redact_model_written` covers any later owner-initiated move. `memory.ollama_allow_remote` keeps its warning.
- **Governance and audit.** `capabilities.memory_writes` and the new `capabilities.memory_sources` scope both apply; every pull, drop and write is a SEL event; items land in declared stores, so `security/memory_audit.scan_memory` covers them.

## Alternatives considered

- **The hand-rolled agent cron** (the issue). Works, carries the debt above, cannot reach the extractor or the Memory page, and spends a model turn to read before another to merge.
- **An agent cron row shipped by the product** (`minimal_context`, `hide_in_chat`, `persistent_session=false`). Reaches the KAS OAuth vault, but spends a model turn on the pull, meets the 180 s deny-fast approval window unless its tools are granted (`dashboard_state.py`), cannot raise a consent card, and hands the owner a cron to own and keep alive.
- **A script cron with `ctx.call_tool`.** LLM-free and audited, but runs under `cc` with the gateway's Slack token stripped (`cron_script_child_env.py`) and no path to an OAuth grant; still a user-owned row.
- **A Knowledge Library source type.** Wrong unit (chunks), wrong extractor (entities and summaries), no memory write path, dead remote sweep; the spec's own boundary says "Not memory".
- **Observe mode.** A prompt-context buffer, channels only, never DMs or mail, never memory.
- **Folding the pull into Dreaming or the idle consolidation.** Dreaming reads stored rows once a day and only proposes; the idle pass is keyed to a session. Both are reused as shape (visit, gates, receipts, seam), not as host.
- **A `memory.sources` block in `config.json`.** Reachable from the Advanced page and, unless deliberately excluded, from a `setting.change` card; the keystone leaf removes that argument.
- **The gateway's Slack bot token as the first connector.** Sees DMs with the bot and tracked channels, blanks non-owner text; it does not reach the owner's DMs with others.

## Open questions

Each names the default this document takes if a maintainer does not rule otherwise.

1. **Write or propose?** Items from a source are written directly (with conflicts becoming proposals as today), reviewable by `source` filter and bulk Forget. The issue's data (0 of 1,078 proposals ever rejected) argues a review queue goes unreviewed; a maintainer may prefer a per-source `propose` mode for sources that admit others' words. Default: write; `propose` in Phase 5.
2. **V1 receipts.** The runner keeps its ledger in `memory_meta` for V1 stores rather than adding `memory_consolidations` to the V1 schema (a one-way door). Default: ledger.
3. **Remote OAuth connections.** The gateway's MCP client cannot present a KAS-vault grant; sources on such servers are refused at add time. An engine-side read path is Phase 5 or out of scope. Default: refuse, Phase 5.
4. **Flag classification.** Keep `dashboard.feature_previews.memory_sources` among the `_CANNOT_WIDEN_SETTINGS` previews (the flag alone reads nothing) or list it as `widen`. Default: keep, with the "Has server behavior" annotation.
5. **Shared access.** When `slack.shared_access.enabled` is on, warn on Add and Confirm, or refuse to run. Default: warn.
6. **Mail.** A generic contract (server, tool, args template, result mapping) or a first-class mail adapter. Default: generic; adapters later, once two servers have been declared by hand.
7. **Others' words as facts.** Admit `project.*` facts and episodes from non-owner rows, with `pref.*`/`user.*` owner-only and lessons `on_topic` at most; or episodes only. Default: admit `project.*`.
