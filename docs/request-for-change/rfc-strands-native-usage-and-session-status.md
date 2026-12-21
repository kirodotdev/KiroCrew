---
title: Integrate Strands into native Crew usage, telemetry and session status
status: draft
author: ZXCharlotte486
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 6f32a1a3
doc-pr: 0
implementation-prs: []
tracking-issues: [55710]
supersedes: []
superseded-by: []
---

# RFC: Integrate Strands into native Crew usage, telemetry and session status

**Status:** draft — feedback requested on scope and coordination with the existing
metrics and providers specifications.
Related: [#55710](https://github.com/kirodotdev/KiroCrew/issues/55710),
[Metrics spec](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/metrics.md),
[Providers spec](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/providers.md),
[rfc-strands-user-providers.md](rfc-strands-user-providers.md).

## Summary

Route Strands execution events into Crew's existing usage and telemetry pipeline so
that the Usage page, the Developer Telemetry page and the session status panel show
correct information when Strands is the active harness. No second ledger; reuse
the existing `TurnUsage`, `context_usage` reset and `turn_usage` event paths,
extending only the fields that are absent.

## Motivation

The token-record layer is generic, but several views break or show misleading values
when Strands is selected. `usage_cost.py::cost_breakdown` sums `credits` or `cost`,
both of which come from KAS or Claude-like metadata frames; a Strands provider
returns `PromptResponse.usage` (input/output/cached tokens) with no credits, no USD
cost and no `_kiro.dev/metadata`. As a result, the per-turn credit and cost views
show zero or nothing for Strands sessions even when tokens have been used. The
context status widget also lacks accurate breakdown data for Strands.

Separately, different providers disagree on whether cached tokens are included in
the input count. This is documented in the current Strands Metrics page and confirmed
in upstream issue #3546. Normalizing across providers requires per-call handling,
not a one-time conversion.

## Data flow

Reuse the existing event path and add only the fields needed to close the gaps:

- **Identity.** Associate each invocation with harness, provider connection, model
  resource, authorized account reference, session/turn, source category and parent.
  Schema version for forward compatibility.
- **Token counts.** Report normalized total input (including cache subset),
  output and reasoning fields where available. Record inclusion semantics and
  coverage per call, not aggregated. Unknown is `null`, not `0`. Auxiliary calls
  (compression, subagents, retries) are attributed separately, not omitted or
  double-counted.
- **Performance.** Model call duration, tool call duration and status, TTFT, output
  speed (TPS). Distinguish single-call values from cumulative; distinguish estimated
  from measured.
- **Cost.** Provider-returned amount and currency; estimated amount from a versioned
  price table, labeled as estimate; actual account/quota snapshot, labeled as
  snapshot. Different currencies, credits and quota units are never summed.
  Unreported cost stays absent, not zero.

**Context status panel.** The status bar shows a thin hollow ring with an adjacent
percentage for the current-request context usage, labeled with the active model. The
expanded panel shows: used/capacity with measurement method, optional segment
breakdown (system prompt, tools, messages, other/unattributed) when sources are
measurable and consistent, model and tool call durations, TTFT/TPS, cache and
session token/fee statistics, and the compression owner and status. Unknown values
display as `—` and a neutral ring, not `0 %`. The ring is a context indicator, not
a pie chart; color may reflect threshold proximity but color alone is not the signal.

**Deduplication.** Event ID and attempt ID prevent double-counting on replay.
Cancellation and failure are reported, not omitted. Privacy and retention settings
apply; no secret values or prompt content in events.

## Acceptance criteria

- The same invocation appears once in native accounting; filtered views over the
  same scope reconcile.
- Tests cover: inclusive-cache input, exclusive-cache input, absent cost, multiple
  providers in one session, retries, cancellation, auxiliary calls and replay.
- Context changes after compression or model switch are reflected without stale
  percentages; current context is not confused with cumulative cached reads.
- Monetary amounts, Kiro Credits and quota units remain separate; provider account
  snapshots are not inferred from local spend.
- TTFT, TPS, tool time and aggregation windows have explicit definitions; host
  telemetry is not used as a billing source.
- New behavior respects existing privacy settings, accessibility and non-Strands
  backends.

## Coordination with Strands upstream

Before implementing, verify the pinned Strands SDK/CLI/Harness event surface on the
version Crew uses. If a required per-invocation field is absent, request it from
`strands-agents/harness-sdk` as a general observability improvement — without
embedding Crew-specific categories or account services in the request. Maintain
compatibility with earlier event schema versions; mark partial coverage explicitly.

The proposed follow-up for account balance and quota views depends on this core
mapping being validated first.

## Non-goals

No new billing service, currency conversion, provider quota scraping, Crew-specific
source enum in the SDK, or second agent loop. No requirement for providers to report
counters they do not support.
