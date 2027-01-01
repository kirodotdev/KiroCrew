---
title: An agent tags its own trace with one external reference, and reads its trace context
summary: "Nothing built; it changes no code. Answers [#53583](https://github.com/kirodotdev/KiroCrew/issues/53583) (`tier:T3`, parked); design sign-off requested from a maintainer. Verified at `ca1ea2bd7d`: every span attribute must be named in `ALLOWED_KEYS` (`tracing/correlation.py`), a Crew session key leaves the host only as a keyed hash, and an inbound `traceparent` (`telemetry.accept_traceparent`, `tracing/inbound.py`) is the only way to set a turn's trace, which the running agent never sees. Proposes `trace_context_get` (read-only) and `trace_annotate`, which sets one reference value on the session under one new fixed key, `kirocrew.external_ref`, behind a default-off `telemetry.agent_ref` switch, inherited by spawned runs."
status: draft
author: bholland-bh
created: 2026-12-15
last-audited: 2026-12-15
audited-at: ca1ea2bd7d
doc-pr: null
implementation-prs: []
tracking-issues: [53583]
supersedes: []
superseded-by: []
---

# RFC: An agent tags its own trace with one external reference, and reads its trace context

- Status: draft. Nothing built; it changes no code. Answers
  [#53583](https://github.com/kirodotdev/KiroCrew/issues/53583) (`tier:T3`, parked); design sign-off requested
  from a maintainer.
- Related: [rfc-otel-tracing.md](rfc-otel-tracing.md) (the tracing design this extends),
  [#1643](https://github.com/kirodotdev/KiroCrew/issues/1643) (its tracking issue),
  [rfc-agent-started-turns.md](rfc-agent-started-turns.md) (turns that open no span, out of scope here).
- Code facts are measured at `ca1ea2bd7d` (main, 2026-12-15).

## 1. Summary

An operator who runs agents for several customer initiatives wants the credits each initiative used. Spans already
carry credits per turn, per agent, and per sub-agent run. They carry nothing that says which initiative the work was
for. This RFC adds the missing join key, narrowly:

1. **`trace_context_get`**, a read-only tool that returns the calling turn's `traceparent` and trace id.
2. **`trace_annotate`**, a tool that sets **one** reference value on the calling session, for example an
   issue-tracker key. The value goes on spans under **one new fixed key**, `kirocrew.external_ref`.
3. A per-install switch, **off by default**, that decides whether the tool may write at all.

It does not add config-named attribute keys. The fixed list of span keys in code stays the only list, and this RFC
asks for one more entry in it, as a reviewed change.

## 2. Motivation

### 2.1 Current state (verified at `ca1ea2bd7d`)

- Every span attribute must be named in `ALLOWED_KEYS` in `src/kiro_crew/tracing/correlation.py`. `clean` in the same
  module drops any other key, so no call site can add one by accident. The module docstring also lists what never
  goes on a span: prompt or completion text, tool arguments or output, file paths, MCP server and tool names.
- Turn spans carry `gen_ai.agent.name`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` and
  `kirocrew.usage.credits`. Roll-up spans carry `kirocrew.usage.credits_total` (`ALLOWED_KEYS`).
- A Crew session key leaves the host only as a keyed hash (`kirocrew.session_key_hash`, `session.id`), made by
  `keyed_hash` in `correlation.py` with a key from the vault. The raw key sits under `kirocrew.local.*`, which the
  OTLP exporter wrapper strips. So an agent cannot match a span to a value it knows by the session key.
- A caller can join a turn to its own trace with an inbound `traceparent`, behind `telemetry.accept_traceparent`
  (`config/sections_telemetry.py`, applied by `begin` in `tracing/inbound.py`). The response carries a `traceparent`
  built by `ids.format_traceparent`. The running agent never sees either value.
- A sub-agent's turns run in the parent turn's trace and wear the parent's `session.id` (`bind_child` and `Origin`
  in `tracing/subagents.py`). The origin table is in memory only: a restart loses it.
- The OTLP metrics export has no token or credit counter, so spans are the only route for spend.

### 2.2 The problem

A person who wants spend per initiative must write the initiative id down somewhere the span data can join. Today
that means steering text that tells each agent to keep an external ledger. It depends on the model following the
instruction every turn, and a skipped step leaves a gap nobody can see.

### 2.3 Who needs it, and why

Engineering leadership and business owners need agent spend associated with customer initiatives and revenue
(reported in [#53583](https://github.com/kirodotdev/KiroCrew/issues/53583)). The runtime records the spans itself, so
a reference written into the trace does not depend on the model remembering a later step.

## 3. Goals

- G1. Credits can be summed by an external reference with one group-by on span data.
- G2. Spawned runs are counted under the same reference as the session that started them.
- G3. An agent can read its own trace context, to write it into an external record.
- G4. The change adds one key to the fixed list and no way to put free text on a span.
- G5. Off by default. An install that changes nothing records nothing new.

## 4. Non-goals

- Config-named attribute keys, or a general "tag the span" tool. Rejected in §10.
- Putting the reference on metrics. Its cardinality is unbounded.
- Recording tool arguments. The tool call's own span stays as it is today: no arguments.
- Slash commands and turns the agent or its engine starts itself. They open no turn span today, so their credits are on
  no span. [rfc-agent-started-turns.md](rfc-agent-started-turns.md) is the place for that.
- Pricing, billing, or any credits-to-money rate. A backend does that.

## 5. Design

### 5.1 `trace_context_get`

Read-only. Returns `{traceparent, trace_id}` for the calling turn, or an empty result when tracing is off. It reads the
open turn with `current_turn` in `tracing/turns.py` and builds the value with `ids.format_traceparent`, from ids this
install produced, never from an echo of anything a caller sent. It is the same value the inbound path already returns
as a response header, so it reveals nothing new. It needs no switch.

### 5.2 `trace_annotate`

Input: `ref`, one string.

- The value must match a fixed shape in code: 1 to 64 characters from `A-Z a-z 0-9 . _ : -`, starting with a letter or
  digit. No spaces, slashes or other punctuation, so a prompt cannot move sentences through it.
- The value still goes through `validate_attrs` (length cap, credential and exfiltration-URL scrub, high-entropy
  check), as every other string attribute does (`clean` in `correlation.py`). It does **not** take the raw-id path
  that random ids take, because an agent writes it.
- The tool runs that same `validate_attrs` check on the value alone when it is written, and refuses a value that
  fails. `clean` in `correlation.py` today drops every non-id attribute when one fails (its `ValueError` branch), and the reference
  joins `TurnTrace.common`, so `clean` changes to drop only the reference when it alone fails: a bad reference
  never takes `gen_ai.agent.name` or the credit keys off the turn's spans.
- A call replaces the previous value. An empty `ref` clears it. At most 10 changes per turn, so a loop cannot flood.
- The tool refuses with a plain error when the switch in §5.4 is off, the value fails the shape, or the scrub blanks it.
- Returns the value now in effect.

### 5.3 Where the value lands

- `kirocrew.external_ref` is added to `ALLOWED_KEYS`. It is a plain string key, not an id key.
- `TurnTrace.__init__` in `tracing/turns.py` already builds `common` from `correlation.clean` and applies it to every
  span of the turn. The session's reference joins `common`, so the turn, `chat`, tool and marker spans all carry it.
- Credits are summed on `chat` spans only. `invoke_agent` repeats the same usage for viewers
  ([rfc-otel-tracing.md](rfc-otel-tracing.md) §7), so a sum over both double counts. The query guide in the
  implementation PR says so, with the group-by.
- **Spawned runs.** `pin_origin` in `tracing/subagents.py` runs while the parent turn is known. It also records the
  parent's reference on `Origin`, and `bind_child` puts it on the child's turns. A child that sets its own reference
  replaces it for its own turns only.
- **Roll-ups.** The `work_item` and `conductor_mode` outcome spans carry `kirocrew.external_ref` when every turn in
  the roll-up had the same value, and omit it otherwise. This is phase 3 and optional.
- **Persistence.** The origin table is in memory only, so the reference must not live only there. Phase 0 settles where
  the per-session value is stored (§9). A restart then keeps it.

### 5.4 Switch

One setting in the `telemetry` section next to `accept_traceparent`: `telemetry.agent_ref`, boolean, default `false`.
Traces enabled is a precondition. With either off the tool refuses, and no span carries the key.

### 5.5 Never on metrics

The metrics schema in `metrics/schema.py` is untouched. A test asserts the key is absent from every metric attribute
set.

## 6. Migration plan

Each phase is one pull request and can be abandoned alone.

| Phase | Change | Exit criteria |
|---|---|---|
| 0 | Probe: where a per-session value is stored so it survives a restart and a session resume. Write the verdict into this RFC. | The RFC names the store and cites the symbol. |
| 1 | `trace_context_get` | With tracing on, the tool returns a `traceparent` whose trace id equals the turn span's trace id. With tracing off it returns an empty result. |
| 2 | `kirocrew.external_ref` in `ALLOWED_KEYS`, `trace_annotate`, `telemetry.agent_ref`, spawn inheritance | Acceptance tests in §7. |
| 3 | Roll-up outcome spans carry the value when uniform | A `work_item` whose turns share a value shows it, and one with mixed values shows none. |

Phase 1 stands alone: even without phase 2 an agent can write the trace id into an external record.

## 7. Acceptance tests

1. With `telemetry.agent_ref` on and tracing on, a turn calls `trace_annotate` with `ABC-123`. Every span of that turn
   and of later turns of the session carries `kirocrew.external_ref = ABC-123`.
2. A sub-agent the session spawns has turn spans in the parent's trace that carry the same value.
3. With the switch off, the call is refused and no span carries the key.
4. A value with a space, a slash, more than 64 characters, or a credential-like string is refused or blanked, and no
   span carries it.
5. Summing `kirocrew.usage.credits` over `chat` spans, grouped by `kirocrew.external_ref`, equals the sum of the
   usage-file credits for the same turns.
6. With content capture off, the `execute_tool` span of the `trace_annotate` call carries no argument text.
7. The key is absent from every OTLP metric.
8. `trace_context_get` returns a `traceparent` that `ids.parse_traceparent` accepts.

## 8. Security considerations

- **Agent-written values on an exported span.** This is the new risk. An agent that has read untrusted text could try to
  carry data out through the value. The fixed shape (64 characters, no spaces), the scrub, the 10-change cap and the
  default-off switch bound it. Spans still go only to a destination the operator configured, behind the existing
  egress governance.
- **No new key by configuration.** An operator cannot name an attribute, so the list in code stays the review point.
- **Tool arguments stay off spans.** The key holds a value an operator opted to record. It is not a tool-argument
  capture and does not change §9.1 of [rfc-otel-tracing.md](rfc-otel-tracing.md).
- **Forgery.** A session can set any value in the shape, including another initiative's. The reference is an
  attribution aid, not an access control. Anyone who needs a trusted join must write the reference from the operator's
  side, such as a webhook caller, which the inbound path already allows.
- **Raw keys.** This design does not add a raw Crew session key to any exported span.

## 9. Open questions

Each has a proposed default that applies until a maintainer decides otherwise.

- **Q1. Where the per-session value is stored (phase 0).** *Default: the session record the gateway already persists,
  not the in-memory origin table.*
- **Q2. One reference or several.** An initiative and an epic may both matter. *Default: one key, one value. A caller
  who needs two joins them in the backend.*
- **Q3. Operator-narrowed shape.** An operator could restrict values to a prefix list so only known initiative ids pass.
  *Default: not in this RFC. The fixed shape applies.*
- **Q4. Value scrubbing for ticket-like ids.** The `validate_attrs` entropy check could blank a long random id.
  *Default: ids of the form `ABC-123` pass. A random uuid may not, and the tool says so in its error.*
- **Q5. Tool placement.** Both tools in the core server, or in a separate built-in app. *Default: core, beside the
  other session directives.*

## 10. Alternatives considered

- **Config-named keys** (`telemetry.agent_attributes_allow`). Rejected: it moves the key list from reviewed code to
  per-install config, which the maintainers' design avoids.
- **Derive the trace id from the external id and send it as `traceparent`.** Works for HTTP and webhook callers only. A
  dashboard chat cannot set it. Kept as the documented route for those callers.
- **A separate credit log per run, joined on run id.** Works, but depends on the agent writing the log, and so repeats
  the brittleness in §2.2.
- **Export the session's existing tags.** Tags are a human-owned board, and agent writes go through a protected grants
  store ([rfc-agent-self-tagging.md](rfc-agent-self-tagging.md)). One tag per initiative would put an unbounded set of
  names in that store. Rejected.
- **Free-form attributes.** Rejected for the reasons in §8.
