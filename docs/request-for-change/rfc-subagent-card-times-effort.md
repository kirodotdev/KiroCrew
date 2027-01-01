---
title: Sub-agent cards show start/end times and effective reasoning effort
status: draft
author: hanhtd2
created: 2026-12-03
last-audited: 2026-12-03
audited-at: dca517fb
doc-pr: 46901
implementation-prs: []
tracking-issues: [46641]
supersedes: []
superseded-by: []
---

# RFC: Sub-agent cards show start/end times and effective reasoning effort

- Status: Draft (answers [#46641](https://github.com/kirodotdev/KiroCrew/issues/46641); acceptance requested from a maintainer)
- Author: hanhtd2
- Created: 2026-12-03
- Related: [#46641](https://github.com/kirodotdev/KiroCrew/issues/46641), [#13628](https://github.com/kirodotdev/KiroCrew/issues/13628), [rfc-worker-model-inheritance.md](rfc-worker-model-inheritance.md)

## Summary

Each sub-agent card in the dashboard Subagents panel (`SubagentPane` in `website/src/pages/chat/ActivityViewer.tsx`) should show two facts the gateway already knows:

1. Wall-clock start time (`Started HH:MM:SS`) and, once finished, end time (`Ended HH:MM:SS`, or `Ended <date> HH:MM:SS` across midnight, derived from `started + elapsed`) in the viewer's local time zone, with full local date and time on hover when not today.
2. An effective reasoning-effort chip beside the model chip, showing the resolved level, its source (`call`, `light_tier`, `role_default`, or `session_default`), and the harness verdict (`applied`, `dropped`, or `pending`), styled like the existing model-downgrade warning chip when dropped and omitted when no effort applies.

Both fields ride on `subagent_spawn`, `subagent_snapshot`, and `subagent_done` frames and survive gateway restarts through both durable panel stores.

## Motivation

Today a sub-agent card shows only relative elapsed duration (`CardElapsed`) and the model chip. Operators auditing a long session or a multi-wave dispatch cannot tell from the panel when a child ran, which cards overlapped in wall-clock time, or whether a run happened before or after a gateway event.

Reasoning effort is also opaque in the UI. A dedicated run can inherit effort from the caller (`reasoning_effort`), the light tier (`agent.role_efforts["subagent_light"]`), the sub-agent default (`agent.role_efforts["subagent"]`), or the session default (`KiroCrewConfig.resolve_session_effort`), and the harness may apply, step down, defer, or drop it. Today that verdict appears only in the HTTP `POST /api/spawn` receipt for explicit caller overrides; the dashboard card never shows it, so a dropped effort looks identical to an applied one.

## Goals

- Show local start time on active and finished cards, and local end time on finished cards, without breaking existing elapsed-time display.
- Show the effective reasoning-effort level, source, and harness verdict beside the model chip whenever a non-empty effort applies.
- Reconstruct accurate start/end times and effort chips after tab reload, WebSocket reconnect, and gateway restart.
- Keep wire and persistence changes additive, trust-boundary validated, and backward-compatible with older records and clients.

## Non-goals

- Token counts on the sub-agent card (explicitly rejected as not planned in [#13628](https://github.com/kirodotdev/KiroCrew/issues/13628)).
- Changing how models, reasoning effort, or light-tier defaults are chosen or enforced.
- Changing the HTTP `POST /api/spawn` receipt payload (it keeps its existing prose notes unchanged).
- Adding `requested_model` or `resolved_model` replay to `build_persisted_subagent_frame` (the effort chip reads its own fields).
- Changing native/engine sub-agent effort handling (engine cards do not receive Kiro Crew effort overrides and omit the effort chip, though their frames still carry `started`).
- Redesigning the Subagents panel layout or adding a user-configurable time-zone setting.

## Tenets alignment

- **Tenet 1, Safety first:** every action should be auditable. Showing a `dropped` or `pending` effort verdict beside the model chip makes a silent downgrade visible instead of hiding it behind a plain model label.
- **Tenet 3, Easy to use:** no new setting and no migration. The design reuses the stored `started` and `elapsed`, the existing `effort_drop_reason` / `effort_applied_note` / `effort_pending_note` resolvers, and the existing `fmtDateFields` / `fmtDateTime` formatters.
- **Tenet 8, Everything is an app:** the new data rides on the same `subagent_*` frames and durable records any surface reads, not on panel-only state, so an app that renders sub-agent runs gets the same fields the built-in panel does. All additions are optional, so older readers keep working.

## Current state on main (verified)

Verified at `dca517fb`:

- **Data model** (`src/kiro_crew/subagent_parts/run_record.py`): `SubagentInfo` stores `started` (wall-clock registration epoch seconds), `_exec_started` (execution start after approval wait), `elapsed` (`time.time() - info.started` in `src/kiro_crew/subagent_manager/run_lifecycle.py`), `requested_model`, `resolved_model`, and `reasoning_effort`. `reasoning_effort` holds only the per-call or light-tier input; it does not record `agent.role_efforts["subagent"]`, `resolve_session_effort`, source, or verdict.
- **Effort resolution & runtime sharing** (`src/kiro_crew/dashboard/messaging_api/spawn.py`, `src/kiro_crew/subagent_manager/run_start.py`, `src/kiro_crew/subagent_manager/run_turn.py`, `src/kiro_crew/mate_worker.py`, `src/kiro_crew/config/loader_config.py`, `src/kiro_crew/subagent_parts/model_choice.py`, `src/kiro_crew/agent_sdk/backends_models.py`, `src/kiro_crew/agent_sdk/backends_sessions.py`):
  - `_light_tier_pins` fills unset effort from `agent.role_efforts["subagent_light"]`. `_sharing_plan_impl` is a pure helper (also called from admission checks in `spawn.py`) that resolves `eff_effort = info.reasoning_effort or _subagent_default_effort(cfg)`.
  - On session-sharing backends (`ACP_BACKENDS_SESSION_SHARING` = `kiro-cli`, `codex`, `kas`), when `use_session_sharing` stays `True`, `acquire_session` returns a bare `AcpSessionProvider` (`src/kiro_crew/acp/session_provider.py`), bypassing `_acp` (`loader_config.py`) and `AcpProvider` (`src/kiro_crew/providers/acp_model_effort.py`) completely; Kiro Crew never pushes `resolve_session_effort` to a shared child session. Only dedicated `AcpProvider` sessions on backends outside `ACP_BACKENDS_EFFORT_AT_LAUNCH` (`frozenset({ACP_BACKEND_STRANDS})`) inherit `KiroCrewConfig.resolve_session_effort(agent, crew_agent)`.
  - Start backend resolution for sub-agents uses `subagent_start_backend` (`mate_worker.py`, which routes crewmate-owned workers through `crewmate_worker_backend`). Static helpers (`_effort_channel`, `_effort_judged_at_session_start`, `effort_drop_reason`, `effort_applied_note`, `effort_pending_note`) treat `backend=None` as Kiro (`"cli_json"`), and `_spawn_effective_model` omits `info.routed_model`.
  - Runtime effort application lives on `AcpProvider` (`src/kiro_crew/providers/acp_model_effort.py`, invoked by `AcpProvider.start` in `src/kiro_crew/providers/acp_lifecycle.py` via `_bind_unbound_effort` and `_apply_initial_effort`); `_set_effort_config_option` can return `False` or step `"max"` down to `"xhigh"` without populating `effort_left_unapplied`. On unpinned `auto` sessions where `served_model` / `effortLevel` binds only after start, effort can settle after `persist_spawn_records`.
- **Spawn and terminal ordering**: At admission, `_log_spawned_impl` (`src/kiro_crew/subagent_manager/admission/pump.py`) creates the run folder (`create_agent_folder`) and writes `subagent/spawned` (`_record_crew_log_spawn_started` -> `on_subagent_spawned`) before `_run_inner_impl` runs. Inside `_run_inner_impl` (`run_turn.py`), `acquire_session` (`turn_session.py`) opens the session (and may fall back from a shared runtime to a dedicated `AcpProvider`, returning the actual `use_session_sharing` flag); `persist_spawn_records` (`turn_session.py`) reads `_resolved_model_of(client)`, writes provenance to `state.json` via `_write_state_off_loop`, and fires `subagent_spawn`.
- **Wire frames**:
  - Live managed `subagent_spawn` (`persist_spawn_records` in `turn_session.py`, wrapped by `_subagent_event` in `src/kiro_crew/slack/gateway_runtime/subagent_wiring.py`), live `subagent_done` (`_report_terminal_guarded_impl` in `src/kiro_crew/subagent_manager/terminal.py`), and in-memory completed replay (`src/kiro_crew/dashboard/ws.py`) omit `started` and all effort fields.
  - `build_subagent_snapshot` (`ws.py`) sends `started` (`a.started`), but no effort fields. `build_persisted_subagent_frame` (`ws.py`) omits `started` and effort fields even though `read_fold_subagent_records` (`ws_subagent_fold.py`) and `read_panel_records` (`subagent_persistence.py`) already return `started`.
  - Native/engine frames in `_native_subagent_sync` and `_native_subagent_close_all` (`src/kiro_crew/dashboard/chat_turn/native_cards.py`), native cancel `subagent_done` in `api_spawn_delete` (`src/kiro_crew/dashboard/messaging_api/run_control.py`), and finished `native_subagent_snapshots` `subagent_done` replay (`ws.py`) all omit `started` even though each holds `started` in memory; only native running snapshots in `ws.py` include `started`.
  - `_panel_record` (`src/kiro_crew/subagent_persistence.py`) derives `elapsed` from `ran_until - started` and ignores `tombstone.get("elapsed")` written by `mark_delivered` / `settle_delivered_batch` (`src/kiro_crew/subagent_persistence_tombstones.py`).
- **Frontend & i18n** (`website/src/hooks/useWebSocket.ts`, `website/src/store/chat/subagents.ts`, `website/src/pages/chat/ActivityViewer.tsx`, `website/src/i18n/enCatalog.ts`, `website/src/i18n/catalogs.ts`, `website/src/i18n/catalogParity.test.ts`): Inline WebSocket casts in `useWebSocket.ts` for `subagent_spawn`, `subagent_done`, and `subagent_snapshot` omit `started` (on spawn/done) and all effort fields. `sseSubagentSpawn` stamps `Date.now()` with no `started` wire path, and `sseSubagentDone` reads `started` only via `engineStartOf` (gated on `p.engine === true`), falling back to `Date.now() - elapsed * 1000` for non-engine cards. `SubagentPane` renders `CardElapsed` (`subagent-run-stats`) and `subagent-model`, with no clock times and no effort chip. Hand-authored English i18n keys live in `website/src/i18n/locales/en.manual.json` (merged with codemod-generated `en.json` by `enCatalog.ts`); `AUTHORED_CATALOGS` ships 11 non-English catalogs (`zh-CN`, `hi`, `es`, `fr`, `bn`, `pt`, `ru`, `de`, `ja`, `ko`, `it`) plus dev-only pseudolocale `en-XA`, all checked by `catalogParity.test.ts`.

## Design

### Data model

Extend `SubagentInfo` (`src/kiro_crew/subagent_parts/run_record.py`) with four optional fields (all default `""`, keeping `reasoning_effort` intact for callers):

- `effective_effort: str` — resolved level applied or attempted (for example `"low"`, `"medium"`, `"high"`, `"xhigh"`, `"max"`), or `""` when no effort applies. When a harness steps down a requested level (such as `"max"` to `"xhigh"`), `effective_effort` records the applied level.
- `effort_source: str` — `"call"`, `"light_tier"`, `"role_default"`, `"session_default"`, or `""`.
  - `_light_tier_pins` (`spawn.py`) marks `"light_tier"`; explicit caller input marks `"call"`; `_run_inner_impl` (`run_turn.py`) marks `"role_default"` when `_subagent_default_effort(cfg)` fills an unset effort; otherwise, only for dedicated `AcpProvider` runs (`not use_session_sharing`) on backends outside `ACP_BACKENDS_EFFORT_AT_LAUNCH`, `_run_inner_impl` checks `cfg.resolve_session_effort(agent, crew_agent)` and marks `"session_default"`. `_sharing_plan_impl` stays pure and does not mutate `SubagentInfo` or attribute `session_default`.
- `effort_verdict: str` — `"applied"`, `"dropped"`, `"pending"`, or `""`.
- `effort_reason: str` — closed structured reason code (never free-text English prose), complementing the structured slot fields in `src/kiro_crew/dashboard/chat_api/slot_effort.py`, so the frontend localizes every tooltip and `aria-label`:
  - Applied: `"applied_overlay"`, `"applied_config_option"`, `"applied_launch"`, `"stepped_down"`.
  - Pending: `"unpinned_model"`, `"advertised_at_start"`.
  - Dropped: `"backend_unsupported"`, `"model_unsupported"`, `"option_unavailable"`, `"level_not_advertised"`, `"apply_failed"`.

### Verdict lifecycle and provider contract

1. **Pre-session start backend**: In `_run_inner_impl` (`src/kiro_crew/subagent_manager/run_turn.py`), resolve the pre-session backend with `mate_worker.subagent_start_backend(cfg, execution, info.backend)` (never `select_provider_backend`, which misses crewmate-owned workers, and never passing `backend=None` as a proxy for Kiro). Keep `_sharing_plan_impl` (`run_start.py`) pure.
2. **Public `AcpProvider` effort-outcome contract**: Add a public read-only accessor (`effort_outcome`) on `AcpProvider` (`src/kiro_crew/providers/acp_model_effort.py`) ONLY — leave `AcpSessionProvider` (`src/kiro_crew/acp/session_provider.py`) unchanged because shared-runtime sub-agents bypass `AcpProvider` effort push completely. Populate `effort_outcome` in `_apply_initial_effort` and `_bind_unbound_effort` to distinguish:
   - applied cleanly (overlay, config option, or launch argv),
   - applied via harness step-down (recording the actual applied level and `"stepped_down"`),
   - pending when unpinned (`"unpinned_model"`) or awaiting option advertisement (`"advertised_at_start"`),
   - dropped when `_set_effort_config_option` returns `False` (`"option_unavailable"` or `"level_not_advertised"`), raises (`"apply_failed"`), or fails model/backend checks (`"model_unsupported"` / `"backend_unsupported"`).
   Non-ACP, shared `AcpSessionProvider`, or raw/CC clients without `effort_outcome` fall back safely via `getattr` without raising.
3. **Post-session resolution and single-owner provenance write**: After `acquire_session` returns `(client, ..., use_session_sharing)`, determine the live backend via `_provider_shape_backend(client)` (`src/kiro_crew/providers/acp.py`, which reads `client.backend` on `AcpSessionProvider` and `getattr(client.client, "backend", "")` on `AcpProvider`), falling back to `start_backend` only when `live_backend is None` (preserving `""` for `ACP_BACKEND_KIRO` across failover hops). Pass that resolved backend and `eff_model` (including `info.routed_model`) into a backend-aware verdict helper in `model_choice.py` (`_effort_judged_at_session_start`, `_effort_channel`). Only when `not use_session_sharing` and the backend is outside `ACP_BACKENDS_EFFORT_AT_LAUNCH`, resolve `cfg.resolve_session_effort(agent, crew_agent)` as `"session_default"` if no explicit/light-tier/role effort was set; when `use_session_sharing` is `True` and `eff_effort` is empty, leave all four effort fields `""`. Reconcile `info.effective_effort`, `info.effort_verdict`, and `info.effort_reason` from `client.effort_outcome` **inside `persist_spawn_records`** (`src/kiro_crew/subagent_manager/turn_session.py`), immediately after `_resolved_model_of(client)` and **before** the single-owner provenance `_write_state_off_loop` to `state.json` and the `subagent_spawn` emit. Keep `effort_drop_reason`, `effort_applied_note`, and `effort_pending_note` working for `POST /api/spawn`.
4. **Mid-run settlement refresh and terminal re-check**: If `info.effort_verdict == "pending"` settles during the run after `persist_spawn_records` (for example on unpinned `auto` sessions once a concrete model binds or a turn updates `client.effort_outcome`), update `SubagentInfo`, persist the settled fields to `state.json` via `_write_state_off_loop`, and push an updated `subagent_snapshot` frame so running dashboard cards update immediately instead of waiting for completion. Re-check `effort_outcome` once more before `_report_terminal_guarded_impl` (`terminal.py`) emits `subagent_done`, updating `state.json` if anything changed.

### Wire frames

All additions are optional keys on existing frames and omitted when unknown or empty (matching `build_persisted_subagent_frame`'s omit-when-absent rule):

| Field | Type | Emitted on | Notes |
|---|---|---|---|
| `started` | `float` (epoch seconds) | Every `subagent_spawn`, `subagent_snapshot`, and `subagent_done` producer (managed live/replay/persisted, native `_native_subagent_sync` / `_native_subagent_close_all`, `api_spawn_delete` native cancel, and finished `native_subagent_snapshots` replay in `ws.py`) | Uses `info.started`, persisted `record["started"]`, or native tracker/card `started`. Omitted only if `<= 0` or absent on disk. |
| `effective_effort` | `string` | Managed `subagent_spawn`, `subagent_snapshot`, `subagent_done` (live, in-memory replay, persisted replay) | Omitted when no effort applies, on shared-runtime runs without effort, on legacy records, and on native/engine cards. |
| `effort_source` | `"call" \| "light_tier" \| "role_default" \| "session_default"` | Same managed builders | Present only alongside `effective_effort`. |
| `effort_verdict` | `"applied" \| "dropped" \| "pending"` | Same managed builders | Present only alongside `effective_effort`. |
| `effort_reason` | Closed enum string | Same managed builders | Optional structured code for localized tooltip and `aria-label`. |

End time is not sent as a separate wire field; finished cards derive `endedAt = startedAt + elapsed * 1000` so `Started`, `Ended`, and `CardElapsed` never disagree.

### Persistence, trust boundary, and backward compatibility

Both durable stores already persist `started` (`subagent/spawned` envelope `time` in the crew log, and `"started"` in `state.json` via `create_agent_folder` in `src/kiro_crew/subagent_persistence_state.py`), so replayed cards gain accurate `Started` / `Ended` times immediately even for runs recorded before this change.

- **Crew log (primary)**: Leave `subagent/spawned` unchanged because `_log_spawned_impl` emits it at admission before session start settles the verdict (matching `_child_sid_field` in `emit_children.py`) and `read_fold_subagent_records` replays closed rows only. Add optional `effective_effort`, `effort_source`, `effort_verdict`, and `effort_reason` to `subagent/completed` and `subagent/failed` (`EntrySubagentCompleted`, `EntrySubagentFailed` in `src/kiro_crew/crew_log/entry_types_delegated.py`), emit them from `on_subagent_completed` / `on_subagent_failed` (`src/kiro_crew/crew_log/emit_children.py`, called by `_record_crew_log_terminal` in `terminal.py`), fold them in `SUBAGENT_ROW_KEYS` / `_subagents_step` (`src/kiro_crew/crew_log/projection_subagents.py`) so post-spawn settled verdicts and stepped-down levels survive restarts, and forward them in `read_fold_subagent_records` (`src/kiro_crew/dashboard/ws_subagent_fold.py`).
- **Run folder fallback (`state.json` + `tombstone.json`)**: Write the four optional keys in `persist_spawn_records` (`turn_session.py`) as part of the single-owner provenance write (and update them on mid-run or terminal settlement), and read them in `_panel_record` (`src/kiro_crew/subagent_persistence.py`). In `_panel_record`, prefer a positive finite `tombstone.get("elapsed")` over `ran_until - started` so `Ended` does not include parent delivery wait when `result.txt` is absent.
- **Trust boundary validation**: `state.json` (`~/.kiro/crew/subagents/{id}/state.json`) is sealed read-only to the child by `_CREW_READONLY_LEAVES`, but validate all four effort fields against closed allowlists (known effort levels plus closed `effort_source`, `effort_verdict`, and `effort_reason` sets) in `_panel_record`, `emit_children.py`, and `read_fold_subagent_records` as defence-in-depth in case a future change or another writer alters the file; drop any unexpected or malformed value instead of forwarding untrusted text.
- **Legacy records**: Absent keys remain absent in `build_persisted_subagent_frame`. Readers never synthesize `""` or `"none"`; legacy cards show start/end times and omit the effort chip.

### Continuation and retry

Thread `effort_source` through the full spawn/queue lifecycle: `api_spawn` / `_light_tier_pins` (`spawn.py`) -> `SubagentManager.spawn` / `spawn_impl` (adding an explicit internal `_reasoning_effort_source: str = ""` parameter and storing `"_reasoning_effort_source"` in `queue_params` in `src/kiro_crew/subagent_manager/admission/gate.py`) -> `taskq_build_record` / `taskq_accept` (`src/kiro_crew/subagent_manager/admission/taskq_bridge_accept.py`) -> `_window_entry` rehydration (`src/kiro_crew/subagent_manager/admission/taskq_bridge_window.py`) -> `state.json` (`persist_spawn_records`).

- `spawn_continue` (`_continue_prelude_impl` in `src/kiro_crew/subagent_manager/continuation.py`) creates a new `SubagentInfo` with its own `started` and `elapsed`, inheriting `reasoning_effort` and `effort_source` from live `original` or `recorded_row` in `state.json` unless a new `model` is named (per `rfc-worker-model-inheritance.md`), and runs `_run_inner_impl` so dedicated vs shared-runtime `session_default` resolution and live verdict reconciliation apply identically.
- `POST /api/spawn/{id}/retry` (`_retry_failed_run` in `src/kiro_crew/dashboard/messaging_api/run_control.py`) spawns a new run with its own `started` / `elapsed` and forwards both `old.reasoning_effort` and `old.effort_source` so a retried light-tier run keeps `"light_tier"` instead of reading as `"call"`.

### Frontend rendering and i18n

- **Types, WebSocket handler, and store (`website/src/types/index.chat.ts`, `website/src/hooks/useWebSocket.ts`, `website/src/store/chat/subagents.ts`)**: Add optional `effectiveEffort`, `effortSource`, `effortVerdict`, and `effortReason` on `SubagentActivity`, and update the inline payload type casts (`data as { ... }`) for `subagent_spawn`, `subagent_done`, and `subagent_snapshot` in `useWebSocket.ts` to include `started` and all four effort fields. In `subagents.ts`, replace `engineStartOf` (which gates on `p.engine === true`) with a general `wireStartOf` accepting any finite positive `started` for all managed and native cards, used in `sseSubagentSpawn` (including the `existing?.status === 'pending'` early-return branch), `sseSubagentDone` (updating both `startedAt` and `endedAt = startedAt + elapsed * 1000` so `Started` never renders after `Ended` on reload/reconnect), and `sseSubagentSnapshot` (also updating effort fields on mid-run settlement snapshots). When a replayed `subagent_done` arrives without `started` (an older gateway) and no card exists, set `startedAtAssumed: true` so the card hides fabricated clock times while keeping `elapsed`; clear `startedAtAssumed` when `subagent_spawn` transitions a `pending` card to `running`.
- **Clock times (`website/src/pages/chat/ActivityViewer.tsx`)**: Render a compact muted timing line (`data-testid="subagent-run-times"`) directly beneath the `SubagentPane` header row so it stays visible when collapsed and wraps cleanly on narrow/mobile widths. Format timestamps through `fmtDateFields` / `fmtDateTime` (`website/src/i18n/format.ts`, matching `fmtTime` — never raw `Intl` or `toLocaleTimeString`) in the viewer's local time zone with `font-mono tabular-nums`:
  - Running (`!isPending && !retired && !a.startedAtAssumed`): `Started HH:MM:SS`
  - Finished (`isDone && !retired && !a.startedAtAssumed`): `Started HH:MM:SS · Ended HH:MM:SS` when `startedAt` and `endedAt` share a local calendar day, and `Started HH:MM:SS · Ended <local date> HH:MM:SS` when a run crosses midnight.
  - Wrap each timestamp in `<time dateTime={iso}>`. Attach a `title` tooltip formatted with `fmtDateTime` whenever the timestamp's local date differs from today, and expose full local date+time in `aria-label`.
- **Effort chip (`website/src/pages/chat/ActivityViewer.tsx`)**: Render `<code data-testid="subagent-effort">` immediately beside `data-testid="subagent-model"` when `a.effectiveEffort` is set. Map `effortSource`, `effortVerdict`, and `effortReason` to localized `title` and `aria-label` strings via `i18nT` (never relying on color or icon alone and never splicing raw backend English prose).
- **i18n pipeline**: Add hand-authored English strings under `pages.chat.activityViewer.*` in `website/src/i18n/locales/en.manual.json` (merged with codemod-generated `en.json` via `website/src/i18n/enCatalog.ts`; never hand-edit generated `en.json`). Translate all 11 non-English locale catalogs (`zh-CN`, `hi`, `es`, `fr`, `bn`, `pt`, `ru`, `de`, `ja`, `ko`, `it`) using `website/scripts/i18n-translate.mjs` (`emit` / `verify` / `merge`) and regenerate dev-only `en-XA.json` with `website/scripts/gen-pseudolocale.mjs` so `website/src/i18n/catalogParity.test.ts` passes across all 11 non-English catalogs plus `en-XA`.

### Effort-chip states

| `effectiveEffort` | `effortVerdict` | Visible chip | Styling | Localized tooltip and `aria-label` (via `i18nT`) |
|---|---|---|---|---|
| Absent / `""` | Any | Omitted | — | — |
| Set (e.g. `high`) | `applied` | `high` (or stepped-down level, e.g. `xhigh`) | Neutral/accent chip matching resolved model chip (`text-accent/70 bg-accent/10`) | Level + source + localized applied or stepped-down reason (e.g. `Reasoning effort: high (role default) — applied`) |
| Set (e.g. `high`) | `pending` | `high` | Muted chip (`text-muted bg-bg-hover`) | Level + source + localized pending reason (e.g. `Reasoning effort: high (per-call) — pending session start`) |
| Set (e.g. `high`) | `dropped` | `<AlertCircle /> high` | Amber warning chip matching model downgrade (`bg-warn-subtle border border-warn/20 text-warn-text`) | Level + source + localized drop reason (e.g. `Reasoning effort: high (light tier) — not applied: model does not support effort`) |

## Alternatives considered

- **Send an explicit `ended` timestamp on `subagent_done`**: Rejected. Both durable stores already store `started` and duration (`ms` / `elapsed`). A second clock field invites drift between `Ended - Started` and `CardElapsed`, whereas `started + elapsed` is guaranteed consistent and works immediately on existing persisted records.
- **Place `Started` / `Ended` inline in the `SubagentPane` header row**: Rejected. The header already packs status, identity, wave, model, effort, elapsed, Cancel, and collapse controls onto one flex line; narrow panels would clip either the model chip or clock times.
- **Send free-text `effort_verdict_detail` prose on the wire**: Rejected. Free-text English strings bypass i18n localization and widen the `state.json` trust boundary. Closed `effort_reason` codes validate cleanly on read and localize across all 11 non-English locales.
- **Expose effort only for explicit caller overrides**: Rejected. Operators configure `agent.role_efforts["subagent"]`, `agent.role_efforts["subagent_light"]`, and session defaults expecting them to apply; hiding non-call drops would leave the most common silent downgrades invisible.

## Rollout, module specs, and compatibility

No feature flag or data migration is required. All wire fields (`started`, `effective_effort`, `effort_source`, `effort_verdict`, `effort_reason`) and durable keys are additive and optional:

- **New backend + old frontend**: Unknown fields on `subagent_spawn`, `subagent_snapshot`, and `subagent_done` are ignored by existing reducers.
- **Old backend + new frontend**: Cards without `started` set `startedAtAssumed` and hide clock times instead of showing fabricated times; cards without `effective_effort` omit the effort chip.
- **Mixed durable records**: Old crew-log entries and `state.json` files already contain `started` and render clock times on restart while cleanly omitting the effort chip.
- **Module specs to update in the implementation PR**: Update `docs/system-specs/modules/subagent.md`, `docs/system-specs/modules/crew-log-emitter.md`, `docs/system-specs/modules/crew-log-projection.md`, and `docs/system-specs/modules/providers.md` in the same commit as the code changes.

## Test plan

Extend existing test suites rather than introducing new harnesses:

- **Backend effort, sources, and provider contract**: `test/test_spawn_reasoning_effort.py` — cover `effective_effort`, all four `effort_source` values (`call`, `light_tier`, `role_default`, `session_default` only on dedicated `AcpProvider` runs outside `ACP_BACKENDS_EFFORT_AT_LAUNCH`, leaving shared-runtime runs without effort blank and handling dedicated fallback), `subagent_start_backend` (including crewmate-owned workers) plus `_provider_shape_backend` live failover resolution (preserving `""` for Kiro), `AcpProvider.effort_outcome` reconciliation (`applied`, `stepped_down`, `dropped` on `_set_effort_config_option` failure, `pending`), mid-run `pending` -> settled `state.json` + `subagent_snapshot` refresh, and `_reasoning_effort_source` round-trip through `gate.py` (`spawn_impl`), `taskq_bridge_accept.py`, `taskq_bridge_window.py`, `continuation.py`, and retry.
- **Wire frames, replay, and trust boundary**: `test/test_subagent_panel_durable_replay.py`, `test/test_subagent_panel_durable_replay_records.py`, `test/test_subagent_panel_fold_replay.py`, and `test/integration/test_subagent_panel_restart_hydration.py` — assert `started` and effort fields across all managed and native frame producers (including finished `native_subagent_snapshots` replay in `ws.py`), `_panel_record` preference for `tombstone["elapsed"]`, closed-allowlist rejection of forged `state.json` effort values, and omission on legacy records.
- **Crew-log projection**: `test/test_crew_log_projection_subagents.py` — assert optional effort fields (including post-spawn settled verdicts and stepped-down levels) round-trip through `subagent/completed` and `subagent/failed` without altering `subagent/spawned` or legacy rows.
- **Frontend store**: `website/src/store/subagentActivity.test.ts` — verify `wireStartOf` across spawn (including `pending` approval transition), snapshot (including mid-run verdict settlement), and done (updating both `startedAt` and `endedAt` without inversion) for both managed and native cards, `startedAtAssumed` fallback when `started` is absent, and `useWebSocket.ts` payload forwarding.
- **Frontend UI & i18n**: `website/src/test/ActivityViewer.test.tsx` (pinning an explicit `timeZone` in every date/time assertion per `website/src/i18n/format.ts`), `website/src/i18n/catalogParity.test.ts`, and `website/src/i18n/localeFormatting.test.ts` — test running vs finished clock times, cross-midnight `Ended` date, different-day tooltip, all four effort-chip states, localized `aria-label` text, and omission on legacy/native cards.

## Open questions

1. **Approval-parked runs (`started` vs `_exec_started`)**: When a spawn sits awaiting user approval before running, `info.elapsed` (`run_lifecycle.py`) is measured as `time.time() - info.started` (registration time) rather than `_exec_started`. **Recommendation:** use `info.started` for `Started` so `Started + elapsed == Ended` stays exact; alternatively switch to `_exec_started` once execution begins (which would require aligning `elapsed` too).
2. **24-hour vs locale clock format**: `fmtTime` in `ActivityViewer.tsx` uses `fmtDateFields(ts, { hour: '2-digit', minute: '2-digit', second: '2-digit' })`, following the active locale's 12h/24h convention. Confirm whether sub-agent card times should keep `fmtTime` (recommended for `localeFormatting.test.ts` consistency) or force `hourCycle: 'h23'`.
3. **Timing line visibility when collapsed**: This RFC keeps the compact timing line visible beneath the header on collapsed finished cards so operators can scan start/end times across a wave without expanding each card. Confirm whether collapsed cards should keep it visible or move it inside the expanded body.

## Acceptance criteria

- Running cards display `Started <local time>` and omit `Ended`; finished cards display both `Started` and `Ended` matching `started + elapsed`, with the local date shown on `Ended` across midnight and a full-date tooltip when not today.
- Managed cards with a resolved effort show the effort chip beside the model chip with accurate source, verdict (`applied`, `pending`, or amber warning `dropped`), and localized `title` / `aria-label` from `effort_reason`, and omit the chip when no effort applies (including shared-runtime runs with no explicit or role effort).
- Reloading the dashboard, reconnecting WebSocket, or restarting the gateway preserves start/end times (including existing persisted runs and native cards) and preserves settled effort chips for newly persisted runs across both crew-log and folder stores, rejecting untrusted `state.json` effort values.
- Legacy records without effort fields and native/engine cards render cleanly without errors or placeholder effort chips.
- All backend and frontend tests in the Test plan pass (with pinned `timeZone` in UI date tests and full parity across all 11 non-English catalogs plus `en-XA`), and the listed module specs are updated in the implementation PR.
