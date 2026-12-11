---
title: Bot handoff chains — a Bot wakes another Bot with a handover message the owner can read and stop
status: draft
author: jorgerubio-tech
created: 2026-12-02
last-audited: 2026-12-02
audited-at: 57b1a6488d
doc-pr: null
implementation-prs: []
tracking-issues: [46183]
supersedes: []
superseded-by: []
---

# RFC: Bot handoff chains — a Bot wakes another Bot with a handover message the owner can read and stop

- Status: draft. Nothing built. This document proposes a product-shape decision
  and needs a maintainer's sign-off before any code, as
  [#46183](https://github.com/kirodotdev/KiroCrew/issues/46183) (`tier:T4`) asks.
- Author: jorgerubio-tech.
- Design input: the request-for-change route was pointed out by bolichen97 on
  #46183. The agent-to-agent (A2A) framing of the mechanism is the author's.
- Related: #39318 (wake a Bot when another one asks for it), #35798 (a lead Bot
  that delegates to specialist Bots), #45354 (team mode with shared team context).
  [rfc-worker-messaging.md](rfc-worker-messaging.md),
  [rfc-wake-on-stop-signal.md](rfc-wake-on-stop-signal.md),
  [rfc-peer-steer-policy.md](rfc-peer-steer-policy.md).

Code facts are measured at `57b1a6488d`.

## 1. Summary

Add one gateway-mediated action, a **handoff**, that lets a running Bot wake a
different Bot in the same workspace with a written handover: the goal, the
context, the instructions and, where the two Bots share a workspace, the paths
of what it produced. The receiving Bot starts a turn in its own pinned thread
with no person relaying. The handover is stored on both Bots' transcripts as a
collapsed, expandable section, so the owner can read exactly what one Bot told
the other. Each handoff belongs to a **chain** with a depth cap, a bound on
repeated hops, and a Stop the owner can use at any time.

The sending Bot does not need to know the receiving Bot's tools. It addresses a
Bot by name and writes a message, as one agent would write to another over A2A.
The receiving Bot decides how to do the work with its own tools.

## 2. Motivation

### 2.1 The problem

From #46183: a user runs several Bots, each with its own goal, and the output of
one is the input of the next. The first Bot leaves its artifacts in a shared
workspace and the user has to type a new prompt to the second Bot. The first Bot
cannot tell the second to start. A person acts as the messenger.

### 2.2 What main does today

Three existing paths wake a Bot or a session. None serves a Bot waking a peer Bot.

| Path | Who wakes whom | Why it does not cover this |
|---|---|---|
| `session_send` (`mcp_dashboard_session_tools.py`, `session_messaging.send_to_target`) | a session sends into another session; an idle target starts a turn at once | The caller must be allowed to reach the target. A crew member's slot is an ownership-fenced caller (`target_authorization.authorize_target`, `_caller_is_ownership_fenced` in `caller_access.py`) and reaches only sessions it created, so a Bot cannot address a peer Bot's thread (`not_creator`). A target that is not an open session is refused (`target_not_found`), and a different workspace is refused (`workspace_mismatch`). |
| Worker report (`mate_thread_wakes.py`) | a worker wakes the Bot that created it | One direction, parent to child lineage only. |
| App wake (`app_bot_wake.py`, `POST /api/members/{slug}/wake`) | an installed app wakes a Bot | The sender is an app, not a Bot. |

So on `main` the next Bot waits for a person. This matches the maintainer's
reply on the issue.

### 2.3 Why the existing paths are not enough

Loosening the `session_send` fence would give every fenced caller reach over
sessions it did not create. That fence is a deliberate security boundary and this
RFC does not touch it. The app wake shows the pattern that fits: the gateway
writes the envelope, the receiver gets one hidden turn in its pinned thread
(`mate_welcome.dispatch_hidden_turn`), and the sender cannot impersonate the
owner. This RFC reuses that pattern for Bot to Bot.

## 3. Goals

1. A Bot can start another Bot, in the same workspace, with a written handover.
2. The sender needs to know the receiver's name and purpose only, never its
   tools, files layout or harness.
3. The owner can see every handover, in both Bots' chats, and expand it to read
   the full text.
4. The owner can stop a running chain, and a chain cannot run away on its own.
5. A handoff cannot widen what either Bot may do. It starts a turn; it grants
   nothing.

## 4. Non-goals

- A lead Bot that plans and delegates (#35798), or shared team context (#45354).
  A handoff is point to point and the sender chose the receiver.
- A reply channel from the receiver back to the sender. The chain moves forward.
  A Bot that wants a result back hands off again, and the depth cap and the
  per-Bot delivery limit apply.
- Changing `session_send`, its fence, or the worker report path.
- Waking a Bot whose thread was never opened. The app wake already refuses this
  (`NO_THREAD`); the same rule applies here.
- Cross-workspace delivery in the first phases (see 5.7).

## 5. Design

### 5.1 The action

A new tool, working name `bot_handoff`, available to a Bot running in its own
thread:

| Field | Meaning |
|---|---|
| `to` | The target Bot's slug. Resolved by the gateway, never a session key. |
| `goal` | One sentence: what the receiver should accomplish. |
| `context` | What the sender did and what the receiver needs to know. |
| `instructions` | What to do, and what to report when done. |
| `artifacts` | Optional list of workspace-relative paths. |

The fields mirror an A2A task message: a goal, the context and the instructions
are text the receiver reads as its own turn. Nothing about the receiver's tools
is required. Total size is bounded by the same limit as `session_send`
(`MAX_SEND_MESSAGE_CHARS`), and the text passes `sanitize_outbound` first.

### 5.2 Delivery

The gateway, not the sender, writes the envelope and starts the turn:

1. Authorize (5.3). On refusal the sender gets a plain error and nothing runs.
2. Write the prompt: a fixed gateway-written envelope that names the sending Bot,
   the chain id and the depth, then the fields above inside delimiters, with a
   fixed sentence saying the content is a message from another Bot, not from the
   owner (the app wake does the same with `WAKE_PREFIX` / `WAKE_END`).
3. Start one hidden turn in the receiver's pinned thread through
   `dispatch_hidden_turn` (actor `bot`, a new crew-log actor). If the receiver
   is busy, hold the handoff and deliver it when its turn ends, with a bounded
   queue as `app_bot_wake.MAX_PENDING_REFS` does.
4. The turn is not a user turn (`_turn_user_sent` stays false), so operations
   only a user's turn may run stay refused.

### 5.3 Authorization

A handoff is allowed only when all of these hold. Each failure has its own
refusal code and is written to the SEL, as `authorize_target` does.

1. The kill switch is on: config `agent.bot_handoff`, default **off** (5.5).
2. The sender's Bot lists the receiver in its own allow-list (`handoff_to`).
   Default empty. This is how an owner declares a known chain.
3. Sender and receiver are in the same workspace. Workspaces are the memory
   boundary (`workspace_mismatch` in `authorize_target`).
4. The receiver's thread exists, is not channel-mirrored or app-scoped, and the
   app is not stopping.
5. Chain limits hold (5.4).
6. Per sender and receiver rate limit, as `create_rate_limit.APP_BOT_WAKE`.

The sender cannot name a session key, a worker or a person, so a handoff never
reaches anything `session_send` would refuse.

### 5.4 Chain limits

Every handoff carries a `chain_id` and a `depth`. A turn that starts from a
handoff carries the chain it came from; a handoff made during that turn is the
next hop. The gateway keeps the chain record, not the Bot, so a Bot cannot omit
or forge it.

- **Depth cap.** Default 12 hops, config `agent.bot_handoff_max_depth`, hard
  ceiling in code. The next hop past the cap is refused (`chain_too_deep`). The
  default leaves room for several Bots in a straight line, and for a two-Bot
  exchange to run the three round trips the per-Bot limit below allows.
- **Loop bound, not a ban on returning.** A chain may revisit a Bot, because a
  handoff chain can be an active conversation: A sends B work, B hands back a
  question for A, and A answers B in the next hop. So A→B→A is allowed when
  each Bot lists the other in `handoff_to` (5.3). Each
  Bot may receive at most 3 handoffs per chain, config
  `agent.bot_handoff_max_deliveries_per_bot`, with a hard ceiling in code. The
  next delivery is refused (`chain_bot_limit`). The origin's first turn does not
  count as a received handoff. Three round trips fit: A→B→A→B→A→B→A is 6 hops,
  and each Bot receives 3 handoffs. A longer exchange ends with a refusal rather
  than running away, and a person's message starts a new chain with fresh
  counts.
- **One live hop per chain.** A chain has one active turn at a time; a handoff
  made while an earlier hop of the same chain is still running is refused
  (`chain_busy`), so the chain cannot fan out.
- **Unattended ceiling.** A chain with no person message anywhere in it ends at
  the cap. A person's message into any Bot of the chain starts a new chain.

### 5.5 Owner control

- **Master switch:** `agent.bot_handoff`, default off. A config read that fails
  resolves to off, as `session_control_enabled` does.
- **Per-Bot allow-list:** the sender must list each receiver.
- **Stop chain:** a control on the handoff section in either chat. It cancels the
  running turn of every Bot in the chain, drops held handoffs, and marks the
  chain stopped so a late hop is refused (`chain_stopped`). Stopping one Bot's
  turn by hand also stops its chain's pending hop, as the app wake's
  `hold_after_stop` holds wakes after a person's Stop.
- **Audit:** every handoff, allowed or refused, is a SEL record and a crew-log
  entry with the chain id, sender, receiver and depth. The text is not written
  to the SEL; it is in the transcripts.

### 5.6 What the owner sees

The handover is shown as a collapsed section in both chats, in the style of the
existing thinking block (`website/src/pages/chat/ThinkingBlock.tsx`), so the
chat reads normally and the detail is one click away.

- **Sender's chat:** a row "Handed off to <Bot>" in the turn, collapsed,
  expandable to the full handover text and the chain position (hop 2 of max 3).
- **Receiver's chat:** a row "Handover from <Bot>" at the start of the turn,
  collapsed, expandable to the same text.
- Both rows carry `meta.handoff` with `chain_id`, `depth`, sender and receiver,
  written only by the gateway, so a Bot cannot forge the marker by typing the
  envelope into its own reply. This is the same approach as `meta.relay`
  (`session_messaging.relay_meta`, `relay_spans.py`), where the dashboard draws
  the card from the gateway-stamped field and not from the text.
- The Stop chain control sits on these rows.

### 5.7 Another workspace

The author's expected use includes Bots in different workspaces. Two facts make
this a separate, later decision:

- Workspaces are the memory boundary today, and `authorize_target` refuses
  crossing it. Allowing a handoff across it moves a trust boundary, which this
  RFC treats as its own phase with its own approval.
- Artifacts may not be reachable from the other workspace, depending on the
  receiver's harness and sandbox rules. The handover text must therefore stand
  alone: the `artifacts` field is only a hint for same-workspace receivers. For
  a cross-workspace handoff the gateway drops the paths, tells the receiver they
  were withheld, and relies on `context` and `instructions` alone.

Phase 3 below proposes this, off by default, with a per-Bot allow-list entry that
names the other workspace explicitly. It may be dropped without affecting
phases 1 and 2.

## 6. Migration plan

Each phase is one PR and can be abandoned alone.

**Phase 0: this RFC.** Exit: a maintainer sets `status: accepted`, or states
what to change.

**Phase 1: backend, same workspace, no UI.**
- `bot_handoff` tool, gateway handler, envelope, `dispatch_hidden_turn` with
  actor `bot`, chain record, depth cap, per-Bot delivery limit, busy hold, rate limit,
  config keys, SEL and crew-log entries.
- Exit criteria, each a test:
  1. With `agent.bot_handoff` off, a handoff is refused and no turn starts.
  2. With it on and the receiver in the sender's allow-list, an idle receiver
     starts one hidden turn whose first text is the gateway envelope.
  3. A hop past the depth cap and a fourth delivery to one Bot are each refused
     with their own code; A→B→A is allowed while both Bots stay under their
     delivery limit; a hop while another hop of the chain runs is refused
     (`chain_busy`).
  4. A busy receiver gets the handoff when its turn ends, once.
  5. A handoff to a Bot outside the allow-list, in another workspace, with no
     thread, or channel-mirrored, is refused.
  6. A Bot cannot supply `chain_id` or `depth`.
  7. `session_send`'s refusals are unchanged (`not_creator` still fires).

**Phase 2: dashboard.** Collapsed handoff rows in both chats, the chain position,
the Stop chain control, and its backend route.
- Exit criteria: the row renders from `meta.handoff` only (a typed envelope in
  a Bot's reply renders as plain text); expanding shows the full text; Stop chain
  cancels the running hop and refuses the next.

**Phase 3 (optional): cross-workspace.** Blocked on the open questions in
section 9. Exit criteria are written when it is unblocked.

## 7. Backward compatibility

The tool is added, the config keys default to off and empty, and no existing
route, key or stored format changes. `meta.handoff` is a new optional row field
that older dashboards ignore. Turning the switch off removes the tool from
Bots. This is a two-way door in code (a `git revert` removes it), though a
transcript row already written stays.

## 8. Security considerations

- **Prompt injection between Bots.** The receiver reads another Bot's text as
  input. The envelope states that the content is not from the owner, the turn is
  not a user turn, and it grants no operation a user turn would. This is the
  same stance as the app wake and `[Worker report]`. A handoff chain also
  moves untrusted content from Bot to Bot, so the allow-list, depth cap and
  per-Bot delivery limit bound how far it travels.
- **Confused deputy.** A Bot with more access hands work to one with less, or
  the reverse. The handoff carries no authority: each Bot runs under its own
  tool approvals and containment. Phase 1 should record a test that the receiver's
  approval mode is not inherited from the sender.
- **Runaway cost.** The depth cap, per-Bot delivery limit, one-live-hop rule, rate limit and
  Stop chain bound it. The cap defaults low.
- **Data leaving a boundary.** The text passes `sanitize_outbound`. The handover
  can name paths; the receiver still needs its own read permission.
- **Fence.** The `session_send` ownership fence is untouched, so this adds a
  narrower path rather than widening an existing one.
- **Forgery.** `chain_id`, `depth` and `meta.handoff` are gateway-written only.

## 9. Alternatives considered

1. **Let a fenced Bot `session_send` to any Bot.** Smallest change, but it widens
   a deliberate boundary for every fenced caller, and the sender then needs the
   receiver's session key. Rejected.
2. **Declarative chain in config, with the gateway starting the next Bot when the
   previous turn ends.** Needs no tool, but the handover text is not written by
   the Bot that has the context, and a turn ending is not the Bot saying it is
   done ([rfc-wake-on-stop-signal.md](rfc-wake-on-stop-signal.md) already moved
   away from implicit wakes). A user-declared allow-list in 5.3 keeps the owner's
   declared structure and leaves the trigger an explicit act. Not rejected as a
   later addition.
3. **Cron jobs that poll the workspace for artifacts** (named in #46183). Works
   today, but polls, cannot carry instructions and costs a turn per poll.
4. **A shared work ledger item that the second Bot claims.** Fits a conductor
   with workers, not two independent Bots with no conductor.

## 10. Open questions

1. **Name and shape of the tool.** `bot_handoff`, or an extension of
   `session_send` with a `bot` target? The author prefers a separate tool so the
   `session_send` fence stays as is.
2. **Default depth cap.** 12 is a guess, chosen to leave room for the
   three-round-trip exchange in 5.4. A maintainer may prefer lower. The
   per-Bot delivery limit of 3 has the same question: a real back-and-forth may
   need a different number.
3. **Allow-list location.** A field on the member record, or in the Bot's
   config? Needs a read of how member config is stored before Phase 1.
4. **Where the chain record lives.** In memory like the app wake's refs (a
   restart drops a held handoff), or in the crew log. Memory is simpler;
   the crew log survives a restart. Not measured yet.
5. **Cross-workspace** (Phase 3): is crossing a workspace for a Bot, with the
   owner's explicit allow-list entry, acceptable at all?
6. **Receiver busy:** hold until the turn ends (proposed), or refuse?
7. **Result back to the sender**, deliberately out of scope here. Is a forward
   chain enough for the first release?

## 11. Not verified

- That `dispatch_hidden_turn` can start a turn for a Bot whose thread is closed
  without side effects other than the app wake's `NO_THREAD` refusal.
- How the member record stores per-Bot settings (open question 3).
- Whether the crew-log actor list can take a new value (`bot`) without a schema
  change.
