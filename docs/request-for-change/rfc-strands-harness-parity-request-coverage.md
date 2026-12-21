---
title: Capability-driven Strands integration across Crew request sources — Bots, Workers, tools, and background jobs
status: draft
author: ZXCharlotte486
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 6f32a1a3
doc-pr: 0
implementation-prs: []
tracking-issues: [55710, 29275, 11988, 39421]
supersedes: []
superseded-by: []
---

# RFC: Capability-driven Strands integration across Crew request sources

**Status:** draft — feedback requested on scope and preferred split.
Related: [#55710](https://github.com/kirodotdev/KiroCrew/issues/55710),
[#29275](https://github.com/kirodotdev/KiroCrew/issues/29275),
[#11988](https://github.com/kirodotdev/KiroCrew/issues/11988),
[#39421](https://github.com/kirodotdev/KiroCrew/issues/39421).

## Summary

Extend Strands coverage from chat sessions to the full set of Crew request sources:
Bots, Workers, background tasks, tools, and automation. The approach is to use a
declared harness capability contract rather than adding more per-harness allow-list
entries.

## Motivation

A working Strands chat backend does not automatically enable Bots, Workers, tools
or background jobs. As of `6f32a1a3`, the December 19 response to #55710 confirmed
that Strands is outside the harnesses used by Bots and Workers on main. Each
existing gap — member sessions (#26744), worker kit, dispatch, Crew Mode, the
host-side control-plane transport for masked sessions (#11988) — currently requires
a source-level per-harness patch. The Windows mask phase-2 landed in #56084; the
remaining structural issues benefit from a declared contract rather than another
round of one-off entries.

## Design

**Source inventory.** Enumerate the actual model-calling entry points for the six
product-level request-source categories (names are labels for Crew's orchestration,
not SDK enums):

| Source | Examples |
|---|---|
| Conversation / decisions | Chat, Bot, guest session, thread, decision |
| System assistance | Title generation, status cards, summaries, speech polishing |
| Knowledge and memory | Knowledge extraction, memory consolidation, skill discovery |
| Collaboration | Conductor, Workers, subagents |
| Tasks and automation | Schedules, heartbeats, task runs, workflows, research |
| Other / unidentified | Custom agents or calls lacking a reliable source |

For each call site: which backend capability flag is checked, how the model is
bound, what the permission path is, and where usage is written. Unsupported entries
are identified as such, not silently skipped.

**Capability contract.** A harness states what it supports — member sessions,
worker kit, per-tool limits, dispatch and panel integration, steering, model/effort
selection, resume — through a versioned manifest. Crew keeps its live-evidence
admission gate; the code paths stop being hardcoded per-harness sets. A
declaration is not proof: registration, sandbox, MCP, lifecycle, recovery,
permissions, and actual feature tests must still agree.

**Host-side control-plane transport.** Sandboxed member and worker sessions need a
way to call Crew's gateway-backed tools without seeing gateway credentials. This
was identified in #11988. The transport is harness-neutral and unblocks any masked
harness for Bots and Workers, not just Strands.

**Configuration precedence.** Reuse Crew's existing orchestration: task/session
overrides, Bot and Worker overrides, category defaults, and a global Strands
default. Unknown source category stays unknown; no silent paid-backend fallback or
permission escalation. Simple model-only calls may use a lightweight path that does
not boot a complete agent loop, but that path still obeys authorization and
accounting.

**Correlation.** Every call propagates the real backend, model, account reference,
session/turn, source category and parent. Lightweight calls are not exempt.

## Acceptance criteria

- A source-level inventory enumerates actual call sites, capability checks, model
  binding, permission path and usage writer for each supported category; unsupported
  entries produce a typed, visible failure, not a silent fallback.
- End-to-end tests cover Bot and Worker lifecycle, approved MCP tools, session
  restore, cancellation, and at least one actual call path per applicable category.
- Source attribution and parent/child linkage remain correct; lightweight calls also
  obey authorization and accounting.
- Existing harnesses, privacy/retention settings and native task scheduling are
  unchanged unless explicitly reviewed.
- Windows availability continues to be governed by the separate reviewed security
  path; the Windows PR (#56084) is not duplicated.

## Non-goals

No second harness, wholesale orchestration rewrite, removal of security gates, or
forced use of Strands by every Bot. No Tiga/Dyna/Gaia integration in this phase.
The exact declaration format should follow existing Agent SDK conventions and be
agreed with maintainers after the inventory. If upstream CLI or session gaps are
confirmed by source testing, they should be reported to `strands-agents/harness-sdk`
separately; this RFC does not ask Strands to implement Crew-specific task
categories.

## Open questions for maintainers

1. Is #29275 the right parent for the capability contract work, or should this be
   filed as a standalone RFC?
2. For the host-side control-plane transport (#11988): does a design already exist,
   or is a new proposal needed?
3. Should the source inventory be done as a read-only audit comment first, before
   an implementation RFC?
