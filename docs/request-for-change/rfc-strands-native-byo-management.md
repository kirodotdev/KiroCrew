---
title: A native Strands BYO management center — overview, providers, models, accounts, tasks and records
status: draft
author: ZXCharlotte486
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 6f32a1a3
doc-pr: 0
implementation-prs: []
tracking-issues: [55216, 55710]
supersedes: []
superseded-by: []
---

# RFC: A native Strands BYO management center

**Status:** draft — feedback requested on scope, ownership, and preferred RFC split.
Related: [#55216](https://github.com/kirodotdev/KiroCrew/issues/55216),
[#55710](https://github.com/kirodotdev/KiroCrew/issues/55710),
[rfc-strands-user-providers.md](rfc-strands-user-providers.md).

## Summary

Add a Crew-native management center for Strands user providers: a sidebar section
covering Overview, Providers, Models, Accounts, Tasks, Records and Settings. The
page is a projection over the existing configuration and model APIs, not a second
database or runtime. The existing settings card (`Your providers`) is kept as a
shortcut. This proposal does not reintroduce Kiro BYO as a second harness.

## Motivation

The v1 RFC landing in rc.2 established a solid single-entry-point for user
providers, vault-backed keys and per-chat model selection. Daily use with more than
a handful of providers and models outgrows the single-card surface quickly: there is
no way to inspect all configured models at a glance, test a connection without
opening every card in turn, or see which providers are active without scrolling
through the settings list. The reference implementation
[Kiro BYO v0.12.0](https://github.com/ZXCharlotte486/KiroBYO) shows one validated
layout for this surface; this RFC proposes the same information hierarchy as a
Crew-native page, without porting any of the plugin's own runtime.

## Proposed behavior

**Single resource service.** Use the existing `agent.strands_providers` store and
Vault for all data; the management UI is a read/write projection over what already
exists. No duplicate config key or separate persistence layer.

**Sidebar entry.** A dedicated entry in the sidebar (or reachable from the existing
settings card) exposes the sub-pages below. Depth, navigation and transition
behavior follow Crew's native conventions.

**Overview.** Provider count, enabled model count, aggregate connection status,
any active errors, and a link to the Records sub-page for diagnostics.

**Providers.** List and edit connections: endpoint, protocol, auth reference
(vault), commercial product/plan label, test connection, model discovery, manual
model IDs, enabled/hidden toggle. Each entry has a stable ID distinct from its
display name. Reuses existing protocol implementations; isolates real per-provider
differences without adding a new one per brand.

**Models.** Search, filter, sort, bulk enable/hide, model capability drawer. The
drawer covers: input/output modalities, tool calling, context and output limits,
reasoning controls and their provenance (vendor declaration, preset, user override,
unknown). Supports manual metadata correction without implying it has been
verified. Stable model resource IDs distinct from wire model ID and display name.
No credential values in the UI, logs or exports.

**Chat model picker.** The existing `<provider>/<model>` picker groups by
connection, supports filtering, navigation to management, and a session-level
default. Reasoning controls in the picker reflect the actual selected model and
protocol: no control is shown for unsupported settings; known unsupported settings
are hidden; unknown state is explicit, not silently omitted.

**Accounts.** Per-connection account snapshot: balance, quota, reset window, plan
label, usage query status. Source is the provider's own account API (where
available) plus local consumption labelled separately. No aggregation across
different currencies or quota units.

**Tasks.** The six Crew request-source categories (conversation, system assistance,
knowledge and memory, collaboration, tasks and automation, other/unidentified) show
their configured Strands backend and model override. Jumps to the native Schedule.
Does not move any execution logic.

**Records.** Filtered view of the same native usage and telemetry data, by Strands
resource (harness, provider connection, model, account, session, channel). No
duplicate ledger.

**Settings.** Default model, connection behavior, migration preview (read-only,
explicit mapping), diagnostics and maintenance. Rollback supported; no silent
credential migration.

## Acceptance criteria

- Existing non-Strands backends, pickers and task configuration are unchanged.
- A provider edit or hide propagates to the picker and task configuration through
  the same resource ID; duplicate display names do not collide.
- The actual outgoing reasoning parameter matches the selected control value and is
  not sent to models that do not accept it.
- The UI handles unknown model metadata, empty history, invalid configuration and
  connection failures without displaying false success.
- Vault and URL approval rules remain enforced; no secret values in exported
  metadata.
- Tests cover keyboard navigation, theme and i18n, config persistence, and rollback.
  Start with the functionality the v1 RFC already supports; expanded account and
  billing views are a separate reviewed change.

## Non-goals

No new engine, router, full account billing service, sandbox redesign, or Strands
upstream change. No Tiga/Dyna/Gaia integration in this phase. The reference
implementation (Kiro BYO v0.12.0) is a design and test source; its runtime is not
ported. If a gap in the upstream SDK or CLI is confirmed by source testing, the
correct path is a targeted general-purpose request to `strands-agents/harness-sdk`,
not embedding Crew UI concepts there.

## Open questions for maintainers

1. Is the sidebar entry the preferred navigation pattern, or should the pages live
   under Settings > Agent Harness > Strands?
2. Should Overview, Providers and Models ship in one RFC or should each sub-page be
   a separate proposal once the data contract is agreed?
3. The existing `rfc-strands-user-providers.md` lists PR3 (account and preset pages)
   as not yet on main. Does that PR3 scope overlap with what this RFC proposes, and
   if so, which should subsume the other?
