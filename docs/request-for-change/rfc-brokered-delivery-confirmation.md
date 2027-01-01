---
title: Commit a brokered inline-collected result on the parent turn's outcome, not on a relay acknowledgement
summary: "Phase 1 is built, as part of [#18743](https://github.com/kirodotdev/KiroCrew/issues/18743): a pooled `kirocrew-core`'s `spawn_sub_agents` reply sends a relayed mark (`DeferredTool.on_relayed`; `relayed_ids` and the `digest` of a reply that names each child by run id), held only for a kiro-cli parent and confirmed only when its attempt lands and the shared ACP parser reported, in the parent's own session, a `completed` call with the same reply (`spawn_call_receipts`); the design is not yet accepted. Recommends this over a broker-to-stub acknowledgement, with no new MCP wire surface. The first draft matched the call's `call_id` in the result text instead of a digest of the reply. That draft was verified at `ea38bdd5e5`: `respond()` in `src/kiro_crew/mcp_shared_wire.py` writes a frame and returns, `mcp_gateway.stub_servers` is empty by default (`config/integration_sections.py`), and the stub answers abandoned requests with error frames (`_emit_error_frames` in `mcp_gateway/stub_bridge.py`); the inline-collection marks it extends were then in the open [#17684](https://github.com/kirodotdev/KiroCrew/pull/17684). Tracks [#18743](https://github.com/kirodotdev/KiroCrew/issues/18743). Re-audited 2026-11-14 against `1d08e941b3`: [#17684](https://github.com/kirodotdev/KiroCrew/pull/17684) closed unmerged; the inline-collection change landed as [#27508](https://github.com/kirodotdev/KiroCrew/pull/27508)."
status: draft
author: kirocrew agent session, directed by jeeshofone
created: 2026-10-28
last-audited: 2026-11-20
audited-at: fc89562d69
doc-pr: 25214
implementation-prs: []
tracking-issues: [18743]
supersedes: []
superseded-by: []
---

# RFC: Commit a brokered inline-collected result on the parent turn's outcome, not on a relay acknowledgement

Status: draft. Acceptance requested from a maintainer of the MCP broker and the sub-agent delivery path. Part of [#18743](https://github.com/kirodotdev/KiroCrew/issues/18743). Main-side references were read at `ea38bdd5e5`. References to the inline-collection mechanism were read on [#17684](https://github.com/kirodotdev/KiroCrew/pull/17684) at head `0592d79154`; #17684 was later closed unmerged, and the same change landed on main as [#27508](https://github.com/kirodotdev/KiroCrew/pull/27508) (`b053285be8`, `DeferredTool.on_answered` in `src/kiro_crew/mcp_shared_calls.py`).

## Summary

A blocking `spawn_sub_agents` call returns its children's results inline. [#17684](https://github.com/kirodotdev/KiroCrew/pull/17684) stops those results from also arriving as `[Subagent completion event]` turns, and it decides when a returned result counts as delivered. On the unbrokered path it records a mark when `respond()` wrote the whole frame into kiro-cli's pipe, holds that mark under the parent attempt that spawned the child, and confirms it only when that attempt lands. On the brokered path (a `kirocrew-core` stubbed through `mcp_gateway.stub_servers`) a reply marks nothing today, so every child's completion is also delivered: a duplicate turn, never a loss.

Issue #18743 asks how a brokered reply should earn the same suppression. Two answers were considered. One is a brokered acknowledgement: the stub confirms each relayed frame back through the broker to the backend, and the commit waits for it. The other is to commit on the parent turn's own outcome, which #17684 already does for the unbrokered path.

This document recommends the second. A brokered reply records a pending mark under its spawning attempt exactly as an unbrokered one does, with `written` replaced by a new `relayed` reason that means "handed to the broker". The mark is confirmed when the attempt lands and kiro-cli's own ACP stream, in the parent's own session, reported that very tool call `completed` with the reply the backend wrote; anything else revokes it. No MCP frame changes, no `kirocrew.*` key travels anywhere, and the only new state is the call's key and a reply digest on each held mark, dropped when the attempt settles, and a capped set of reported calls, each taken by the settle that reads it.

## Motivation

### The gap

Behind the broker, the `kirocrew-core` backend writes its `tools/call` response to its own stdout. The broker relays it to the session's stub, and the stub writes it into kiro-cli's stdin. Two hops follow the backend's write: broker to stub, and stub to kiro-cli. If either loses the frame (kiro-cli stops reading mid-relay, the stub dies after the backend wrote), a result that was already marked delivered reaches the parent turn by neither path.

#17684 closes this for itself by marking nothing on a brokered reply (`on_answered(written)` is True only when `respond()` in `mcp_shared_wire.py` wrote the whole frame into the client's pipe, never for a pooled backend). So the gap is not a loss today. It is a cost: a stubbed `kirocrew-core` pays one redundant model turn per child, which is the cost #17684 exists to remove. Stubbing `kirocrew-core` is off by default (`stub_servers` defaults to empty in `config/integration_sections.py`) and is blocked on this issue.

### Evidence

A live run on an earlier #17684 head (real kiro-cli 2.29.0, brokered `kirocrew-core`, two dashboard turns and one cron turn, recorded in a comment on #17684) relayed 29 brokered responses. Every one confirmed `delivered:true`, none came back false or timed out, and the write-to-empty-pipe drain measured p50 0.02 ms, p95 1.09 ms, max 1.11 ms.

No frame has been observed lost on these hops, and no user has reported such a loss. The case for this work rests on the failure mode and on the duplicate-turn cost, not on an incident.

### Why the earlier design was cut

#17684 carried a brokered acknowledgement for several rounds: a backend capability, a broker offer on each forwarded `tools/call`, a stub marker and answer line, per-connection confirmation tracking, a stub-side pipe read wait, and a bounded backend waiter pool. Review found it outside that PR's goal and sized well past it, with new permanent wire surface on the core MCP relay path. It was removed. This document starts from that review.

## Goals

- A brokered `spawn_sub_agents` reply suppresses its children's completion turns under the same rule as an unbrokered one.
- A result is acknowledged only after kiro-cli reported the call `completed` with the reply unchanged and the parent turn that received it landed. Anything short of that is a revoke, and the completion is delivered: a duplicate, never a loss.
- Each review point #18743 lists under "Clears when" is answered (section 4).

## Non-goals

- Changing any frame the broker, the stub or a backend sends or reads, or the reply's text.
- Confirming delivery for MCP tools other than the inline-collecting `spawn_sub_agents` call. `spawn_status` also has an outcome hook now (`StatusReadAnswer`); on a pooled backend it keeps marking nothing.
- Making a pooled backend's write count as `written`. `written` keeps its #17684 meaning.
- Turning `stub_servers` on for `kirocrew-core` by default. That stays an operator choice; this document only removes the reason it is blocked.
- `spawn_run` delivery, deferring completions while a parent turn is busy ([#17898](https://github.com/kirodotdev/KiroCrew/issues/17898)), and the dashboard-born tab's own window ([#23495](https://github.com/kirodotdev/KiroCrew/issues/23495)).

## 1. Design

### 1.1 What #17684 already does

On #17684 at `0592d79154`:

1. `_commit_settled` (`mcp_shared_dispatch.py`) answers the call, then runs `DeferredTool.on_answered(written)` (`mcp_shared_calls.py`).
2. `wave.py` sends a `mark-collected` for the members whose block survived the `MAX_RESPONSE_LEN` cut. `api_spawn_mark_collected` (`dashboard/messaging_api/run_control.py`) records it only with `written: true`.
3. For every parent but a dashboard-born one (`parent_turns.settles_at_release`), the mark is pending under the attempt that spawned the child (`SessionManager.turn_token`: key, task, epoch), and only when that attempt also read the child done (`_seen_done_under`). A dashboard-born parent has no attempt to settle under: its `written` mark is acknowledged when it arrives (`_settle_collected_on_slot`).
4. Engines call `note_turn_landed` where they decide a turn landed. `settle_turn` ends an attempt: a noted attempt confirms its pending marks, anything else revokes them.
5. `_inline_verdict` (`subagent_injection.py`) answers each delivery route: confirmed is acknowledged, pending is parked, anything else is delivered.

Step 3's dashboard-born exception is no longer on main (#23495): a dashboard tab's own turn holds its marks under its attempt like every other parent's.

Step 4 is already the parent turn's own outcome. Only step 2's admission keeps a brokered reply out of it: `_commit_settled` passes `written and not is_pooled_backend()`.

The issue's body and comments describe an earlier #17684 head, which committed at the backend's write and had a `COLLECTION_PHASES` set (`claim`, `commit`, `drop`). Neither is on `0592d79154`. This document builds on the current head, so the phase-skew rule those comments cite is replaced by the mixed-version rule in section 5.

### 1.2 The change

A brokered reply sends its mark with a reason that says how far the frame got:

| The write | Hook, mark sent | Gateway records |
|---|---|---|
| `respond()` wrote the whole frame to kiro-cli's pipe | `on_answered(True)`: `ids` and `written: true` (as today) | pending under the spawning attempt |
| the reply went to the broker connection (pooled backend) and the write returned without error | `on_relayed(text)`: `relayed_ids` and `digest` (new) | pending under the spawning attempt, for a parent on kiro-cli |
| the write failed or was cut | `on_answered(False)`: nothing | nothing; completions are delivered |

A `relayed` mark is held under the spawning attempt like a `written` one, with one more condition on its confirm. The gateway already reads kiro-cli's ACP stream for the turn, including each `tool_call_update` and its `rawOutput` (`parse_session_update` in `acp/_dispatch_parts/session_update_parser.py`, through `acp/_dispatch_parts/tool_result_events.py`). A `relayed` mark is confirmed only when both hold:

- the attempt landed (`note_turn_landed`, then `settle_turn`), and
- kiro-cli's ACP stream, in the parent's own session, reported a `spawn_sub_agents` call `status: completed` whose output is the reply the backend wrote. The mark carries the SHA-256 `digest` of the reply's text, and the gateway keys it by the parent's ACP session id and that digest. The parser digests the raw MCP result text of each such call in that session, before redaction and the display cut; the mark is confirmed only when that session reported the same digest. A call is a `spawn_sub_agents` call only by the trusted `_meta` pair its `tool_call` frame carried, so the same text from any other tool does not count.

The reply's digest names one call because each result record in the reply carries its child's run id (`id`), on the direct path as well; that field is the one change to the reply. Without it, two calls whose children return the same text would send the same reply, and the report of one would confirm the other even if its reply was lost: its children's completions would be suppressed although the model never received them. With it, a report confirms only the call whose reply it is. The call is not matched by the harness ACP `toolCallId`: the backend cannot read that id, because kiro-cli (3.8.1) sends the MCP request's `_meta.progressToken` as a request-scoped token unrelated to the `toolCallId` (`1` in the observed call).

The digest is needed because the broker can change a reply on the way: past `response_spill_threshold_bytes` it writes the text to a file and forwards its first 16 KiB and the file's path. kiro-cli then reports that call `completed`, but the children past the prefix did not reach the turn inline; its text is not the reply, so it confirms nothing.

The shared ACP parser (`parse_session_update`), which parses every session update of a kiro-cli session on its handle (`AcpSessionHandle`) whichever engine runs the turn, reports each terminal update of such a call to one process-wide set (`spawn_call_receipts`): a `completed` call's text keeps the session's scope and its digest, and any other ending keeps nothing. A second report of the same call (`toolCallId`) that differs voids the call's entry. No engine forwards anything. It reports on kiro-cli only (`harness_backend` in `ACP_BACKENDS_SPAWN_CALL_RECEIPTS`), the harness whose result frames were checked, and only from frames that name the session itself: a native child's frames, which the same handle parses, and a sessionless frame, which a lone session also gets from a co-tenant, never report. A client built directly on `AcpClient` reports nothing. The settle of the attempt holding the relayed mark takes the reply's entry.

A relayed mark names its children `relayed_ids`, not `ids`: a gateway from before #27508 honoured any `ids` mark at once, and would have taken a relayed one as delivered at the backend's write. Every released gateway that has the route answers a body without `ids` with `400 ids_required`; one without the route answers `404`.

A deadline, a stop, a reap, a cancellation or a failure before landing revokes the mark, and so does a turn whose session reported no `completed` call with that reply's text. A written mark for the same child in the same attempt keeps its own evidence. The parked completion then takes its route.

### 1.3 Why this is enough evidence

If the frame is lost after the backend's write, kiro-cli never receives that result. Either the turn stays parked on the call until the engine's deadline, the user's stop or the reap ends it, none of which is a landed stop reason, or the stub answers the call itself. The stub does that when its bridge ends with requests outstanding: `_emit_error_frames` in `mcp_gateway/stub_bridge.py` answers each abandoned id with an error frame. The model may then carry on, so the turn can land, and landing alone would confirm a lost result. Whatever status kiro-cli reports for that call, the stub's error frame is not the reply, so its digest differs and the mark is revoked. The same holds for a broker restart (`stub_link` answers abandoned ids the same way), kiro-cli no longer reading, and kiro-cli's own call timeout.

If the frame arrives, kiro-cli reports the call `completed` with the result in `rawOutput`, the model reads it, and the turn continues. That is stronger evidence than a relay acknowledgement: an acknowledgement proves the stub wrote bytes into a pipe, and this proves kiro-cli parsed the result and the turn went on past it.

One case is left: kiro-cli reports the call `completed` but the model's context does not include the result. A relay acknowledgement is sent before that point too, so neither design covers it.

## 2. Alternatives weighed

### 2.1 A brokered acknowledgement (the cut design)

The stub confirms each relayed `tools/call` response back through the broker to the backend, and the backend's `on_answered` waits for that confirmation before marking.

| | Brokered acknowledgement | Parent turn's outcome (recommended) |
|---|---|---|
| What it proves | the stub wrote the frame into kiro-cli's pipe | kiro-cli reported the call `completed` with the reply unchanged, and the turn landed |
| New wire surface | a capability, an offer field on forwarded `tools/call`, a stub answer line, a backend reply | none on any MCP frame; a relayed body on Kiro Crew's own `mark-collected` route |
| New state | per-connection confirmation table in the broker; waiter pool in the backend | a call key and digest on each held mark and a capped set of reported calls |
| Third-party servers | must never see the offer field, so the broker must strip it per backend | untouched |
| Event loop | the stub's pipe-drain wait must not block its loop; the backend waiter must be bounded and timed out | no new wait; the pooled backend's dispatch thread sends one mark POST, each network attempt with a 5 s timeout and a refused connection retried after a short backoff, where the direct path sends up to two |
| Mixed versions | old stub or old broker answers nothing; silence must be read as a drop, with a timeout per call | old backend sends no relayed mark; old gateway refuses a body without `ids` (section 5) |
| Latency to commit | one relay round trip | the rest of the parent turn |
| A stub error frame after a lost frame | the acknowledgement never comes; revoke | no matching `completed` update; revoke |
| Covers a result kiro-cli reports but drops | no | no |

The acknowledgement commits sooner. Nothing in the delivery path benefits from the sooner commit, because every completion whose mark is pending is already parked until the attempt settles. A commit at the acknowledgement would still wait for the settle to take effect.

### 2.2 Keep marking nothing on a brokered reply

This is #17684's position and costs one redundant turn per child on a stubbed `kirocrew-core`. It stays the fallback: a backend or gateway that does not speak `relayed` behaves this way (section 5).

## 3. Bounds

A relayed mark adds one pair to each held mark (the parent's ACP session id and the digest) and one process-wide set of the replies the ACP stream reported for `spawn_sub_agents` calls, each a session id and a digest, beside the calls they came from, each a session id, a `toolCallId` and a digest or nothing. The set is needed because the ACP update can arrive before the mark's POST. It holds at most 1,024 replies and 1,024 calls, each session id and `toolCallId` at most 128 characters and each digest 64 hex characters, drops the oldest first, and gives each reply up to the first settle that asks for it; a reply no mark names stays until it is dropped, and a dropped one costs a duplicate. Each drop is counted, and the first settle that then finds a report missing logs the count once. Everything else reuses #17684's bounds: one `mark-collected` body carries at most the first 200 child ids, each at most `_COLLECTED_ID_MAX_LEN` (128), and a pending mark lives only as long as its attempt. The implementation PR tests both new bounds.

## 4. The "Clears when" points

| Point from #18743 | Answer |
|---|---|
| Confirmation is asked only for calls that need it (a call with an outcome hook) | Only a call whose `DeferredTool` overrides `on_relayed` sends a relayed mark: the inline-collecting `spawn_sub_agents` call alone. Every other call is relayed exactly as now. |
| A third-party MCP server never sees a `kirocrew.*` key | Nothing is added to any MCP frame's envelope; the reply's result records gain their child's `id`. The relayed mark travels only on the `mark-collected` HTTP body from `kirocrew-core` to its own gateway. |
| Every new table and waiter is bounded in bytes and count | One pair per held mark, dropped at settle, and one set capped in count, id length and digest length (section 3). No waiter is added. |
| No blocking probe runs on an event loop | There is no probe. The dispatcher reads the return of a write it already made, `on_relayed` then sends one mark POST as `on_answered` does, and the `completed` check reads ACP events the gateway already parses. |
| Mixed old and new installs read silence as a drop | Each version mix ends in "deliver the completion" (section 5). |
| Weigh the parent turn's outcome against a brokered acknowledgement | Section 2.1; the outcome is recommended. |

## 5. Rollout and compatibility

One implementation PR, on the `mark-collected` route and `on_answered` contract that #27508 landed.

| Backend (`kirocrew-core`) | Gateway | Result |
|---|---|---|
| before #27508 (v0.11.x) | the same release | marks before the write, and that gateway takes the ids as collected at once, as that release does without this change |
| #27508 or later, without this change | old or new | no mark on a brokered reply; completions delivered |
| new | old | the relayed body has no `ids`, so the old gateway answers `400 ids_required` and records nothing; completions delivered |
| new | new | relayed mark held under the spawning attempt; confirmed on landing with a matching receipt, revoked otherwise |

The new-backend, old-gateway row does not depend on the old gateway reading `written`: every released `mark-collected` route refuses a body without `ids`, and a gateway with no route refuses the POST and records nothing. A gateway and its `kirocrew-core` normally share a version, so the mixed rows only occur during a restart.

The wire contracts #17684's spec marks as changeable until this issue (the `/api/spawn` inline fields, the commit body, `DeferredTool.on_answered`) change by a second body for the commit (`relayed_ids`, `digest`), an `id` in each result record of the `spawn_sub_agents` reply, and a `DeferredTool.on_relayed(text)` hook that runs instead of `on_answered` for a pooled backend's whole write. Its default calls `on_answered(False)`, so `on_answered(bool)` keeps its signature and a call that does not override the hook behaves as before. The states table #17684 added is not in `docs/system-specs/modules/subagent.md` on main; its inline-collection section states the brokered path's rule.

Phases:

1. **Phase 1: `relayed` marks.** `on_relayed` sends a `relayed` mark for a pooled write that returned without error; `api_spawn_mark_collected` records it under the spawning attempt; `settle_turn` confirms it only with the matching `completed` update, which the shared ACP parser notes (section 1.2), so no engine changes. Exit criteria: a brokered `spawn_sub_agents` call whose parent turn lands injects no completion turn; a relay lost after the backend's write, whose stub answers the call with an error frame and lets the turn land, injects every completion (a stub that dies instead leaves the call to kiro-cli, whose report cannot carry the reply either); one whose turn is cancelled, stopped or reaped after the backend's write revokes every mark, so each completion is delivered (a reaped cron turn's is left owed to the next start, as on main); a gateway without the relayed body refuses it.
2. **Phase 2: unblock stubbing `kirocrew-core`.** `docs/system-specs/modules/subagent.md` on main names no #18743 reference, so nothing is left to remove there. Exit criteria: a live run with `kirocrew-core` stubbed, with a cron and a channel parent, matches #17684's unbrokered manual-verification table.

Either phase can be abandoned alone. Without Phase 1, the system keeps #17684's behaviour.

## 6. Security considerations

A relayed mark is accepted only on the existing `mark-collected` route, from the caller that route already admits, under the attempt `turn_token` already checks. It grants nothing a `written` mark does not. A forged relayed mark could at worst suppress a completion turn whose result the turn did not land with; the report check revokes such a mark even when the turn lands, since the report must be kiro-cli's own, in the parent's session, for a reply with the digest the mark names, and that reply names its children by run id. The report proves that this call's reply reached kiro-cli, not which children it carried: the route takes the children from `kirocrew-core`'s `relayed_ids`, as it takes a written mark's `ids`, so it trusts `kirocrew-core` to name only the children that call returned. A report needs a `completed` frame that names that session, whose call `_meta` names `kirocrew-core`'s `spawn_sub_agents`, so model text, another tool's output, a child's frame or another session cannot make one.

## 7. Open questions

1. Should `relayed` and `written` collapse into one reason now that both are settled by landing? Keeping both preserves the record of how far a frame got, which helps when diagnosing a revoke. This document keeps both.
2. The case in section 1.3 where kiro-cli reports a result `completed` but it never reaches the model is covered by neither design. It is out of scope here; a fix would belong in kiro-cli.
3. Matching the `completed` update by digest assumes kiro-cli passes `kirocrew-core`'s text through `rawOutput` unchanged, which `tool_result_events.py` reads today. If it changes the text, the match fails and the mark is revoked: a duplicate, never a loss. A live run on kiro-cli 3.8.1 with `kirocrew-core` stubbed confirmed both the unchanged text and that the MCP request's `progressToken` is not the ACP `toolCallId`. Phase 1 reports on kiro-cli only, and its tests use kiro-cli's captured MCP result frames (`test/fixtures/acp_frames/kiro/spec-servers-off-wire-live.jsonl`). The gateway holds a relayed mark only for a parent whose provider's capabilities say `reports_spawn_call_receipts` (`ACP_BACKENDS_SPAWN_CALL_RECEIPTS`: kiro-cli alone), so on every other harness a brokered reply's completions are delivered again, as before.
