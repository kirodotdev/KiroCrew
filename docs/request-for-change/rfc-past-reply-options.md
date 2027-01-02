---
title: An opt-in row of option buttons under earlier replies
summary: "Nothing built; answers [#61493](https://github.com/kirodotdev/KiroCrew/issues/61493). Verified at `f0f1e60b8f`: `deriveFollowUpOptions` (`website/src/app-sdk/protocol/options.ts`) offers only the newest reply's choices; this proposes an opt-in Transcript setting that draws earlier replies' choices as dimmed buttons under each reply, leaving the 2026-09-13 newest-reply-only decision in force."
status: draft
author: uTakaLomzi
created: 2026-12-29
last-audited: 2026-12-29
audited-at: f0f1e60b8f
doc-pr: 62167
implementation-prs: []
tracking-issues: [61493]
supersedes: []
superseded-by: []
---

# RFC: An opt-in row of option buttons under earlier replies

Status: draft. Nothing built; this document changes no code. It answers
[#61493](https://github.com/kirodotdev/KiroCrew/issues/61493), parked `tier:T3`
for a design. Every code reference was read at main `f0f1e60b8f`.

Related: [`docs/decisions/2026-09-13-options-are-read-from-the-newest-reply-only.md`](../decisions/2026-09-13-options-are-read-from-the-newest-reply-only.md),
which this RFC keeps in force (section 5).

## 1. Summary

Add one setting, **Keep option buttons on earlier replies**, under
Settings → Chat → Transcript, off by default and stored per browser. When it is
on, each earlier assistant reply that ended with an `[OPTIONS: ...]` marker draws
its labels as a row of dimmed buttons under that reply. A click sends the label
as the person's next message, exactly as a follow-up chip does. The reply whose
choices the follow-up bar offers keeps them in the bar only. Nothing else moves:
no card, no sidebar status, no lane, and `has_options` stays newest-reply-only.

## 2. Motivation

### 2.1 Current state

`deriveFollowUpOptions` (`website/src/app-sdk/protocol/options.ts`) walks the
transcript backwards and returns the choices of the newest assistant reply only.
A `user` row that answered a successful turn ends the walk with no options, so
the moment the person sends anything, every earlier reply's choices are gone
from every surface. The bubble itself strips the marker for display
(`parseOptions` in the same file), so the labels are not visible as text either.

### 2.2 The problem

People who drive agents that end most replies with options often want a second
choice from a list a few turns back: they pick "Show me the diff", read it, then
want "Merge it now" from the same list. Today that means scrolling up, finding a
label the bubble no longer shows, and retyping it. The labels are specific
instructions, so retyping is slow and error-prone. #61493 records the request.

## 3. Goals

- A person who wants it can click an earlier reply's choice in one step.
- An earlier choice never reads as a pending question.
- The default experience, and every surface the 2026-09-13 decision governs, is
  unchanged.

## 4. Non-goals

- No change to the follow-up bar or to how the newest reply's choices behave.
- No card, sidebar status, lane, badge or notification for an older ask.
- No change to `has_options`, `options` on a slot, or anything the gateway
  computes.
- No change on Slack, Discord or any other channel: this is a dashboard
  transcript setting.
- No server-side or synced setting; it is per browser like Copy on select.

## 5. Why this does not reopen the 2026-09-13 decision

That decision removed a backward scan that re-surfaced a stale ask *as a
question-shaped card above the composer*, plus a sidebar status and a lane;
the maintainer's verdict was that users "cannot tell it from a real one". This
design differs on each axis that verdict named:

| | Reverted "Waiting on you" card (#10173) | This RFC |
|---|---|---|
| Where | above the composer, far from the reply | under the reply that asked |
| Shape | a question card | dimmed buttons, like history |
| Reach | card, sidebar status, Waiting lane | the transcript row only |
| `has_options` | extended by a 150-row scan | unchanged |
| Default | on for everyone | off; a person turns it on |

The decision names the composer chips as "the only surface for an `[OPTIONS:]`
ask", and this row does draw an earlier reply's choices as clickable buttons.
So accepting this RFC is a narrow exception to that decision, not something the
decision already allows: an opt-in, history-styled row under the reply that
asked, with no card, status, lane or `has_options` change. If a maintainer
accepts it, that maintainer records the exception as a new entry in
`docs/decisions/` beside the 2026-09-13 one, so the implementation PR traces to
a written ruling instead of meeting the decision again.

## 6. Design

### 6.1 Setting

A `SettingsToggle` in `website/src/pages/settings/ChatPanel.tsx`, beside Copy on
select, backed by `usePersistedBool('mc-chat-past-reply-options', false)`. It is
browser-local for the same reason Copy on select is: it changes only how this
browser draws a transcript. Strings live in `en.manual.json`; the generated
settings registry and UI index pick it up so search and the guide find it.

### 6.2 Rendering

`AssistantMessage` gains an optional `onPastOptionSelect(label)` prop. When it is
present, the reply is not streaming, and `parseOptions` finds labels, the bubble
draws them as small bordered buttons at reduced opacity under the reply, fully
opaque on hover or focus. A click calls the prop with the label verbatim.
Offline, the buttons dim and refuse with the same notice as the reply's other
send actions.

`transcriptRendering.tsx` passes the prop only when all hold: the setting is on;
the chat is a local, not remote-bound, slot; no reply is streaming; and this
row's identity differs from the `followUpSourceKey` that `deriveFollowUpOptions`
returned. The identity is the existing `rowIdentity` in `options.ts`, exported
from that module but not from the public `app-sdk/protocol` barrel, so the app
SDK surface does not change.

### 6.3 Sending

The click goes through the page's normal `send`, so it is a user message like
any other: it is queued while a turn runs, it may be steered or merged per the
person's settings, and the agent sees only the label text.

## 7. Migration plan

One phase, one PR, about 100 lines across the four files above plus strings,
generated indexes and one test file.

**Exit criteria:**

- With the setting off (the default), the transcript renders exactly as on main:
  no `past-reply-options` row anywhere.
- With it on, an earlier reply with `[OPTIONS: A | B]` shows two buttons; clicking
  B sends `B` as the next user message.
- The reply whose options the follow-up bar shows draws no row.
- A streaming reply, a remote-bound chat and a reply with no marker draw no row.
- `chatProtocolBoundary.test.ts` stays green: the public protocol surface is
  unchanged.

A working branch exists: `feat/persist-option-buttons` on the author's fork
passes `tsc`, the related vitest files and `npm run i18n:check`.

## 8. Backward compatibility

Compatible. The default is off, nothing is persisted on the gateway, and no
config key, API or SDK export changes. A browser that never sets the key behaves
as main does. Turning the setting off removes the row at once.

## 9. Security considerations

None new. The buttons send text the agent itself wrote into its own reply, through
the same send path a typed message or follow-up chip takes; no approval, tool or
permission flow is involved. Labels are drawn as React text, never as HTML.

## 10. Alternatives considered

- **Show the stripped marker as plain text in the bubble.** Lets people copy a
  label, but still needs a paste and send, and puts raw marker syntax back into
  every reply.
- **On by default.** Rejected: it would change every transcript, and the default
  is the shape the 2026-09-13 decision protects.
- **Keep the follow-up bar's chips for the last N replies.** Rejected: that moves
  older asks onto the ask surface, which is exactly what the decision forbids.

## 11. Open questions

1. Should a reply whose turn ended in an error or a Stop also draw the row? The
   follow-up bar re-offers such a reply's choices today; the design above leaves
   that reply to the bar.
2. Is browser-local right, or should this follow the synced chat config like
   Double-click to edit? Browser-local keeps the change smallest.
3. Does the maintainer accept the narrow exception in section 5, and record it
   as a decision entry? The implementation phase is blocked on this answer.
