---
title: Bot chat caption — hold the tool step, then say how long and about what the Bot is thinking
status: in-progress
author: pepmach, with Kiro Crew
created: 2026-12-16
last-audited: 2026-12-16
audited-at: a4b6154a81
doc-pr: 54044
implementation-prs: [53044]
tracking-issues: [52977]
supersedes: []
superseded-by: []
---

# RFC: The Bot chat caption keeps the tool step and says how long, and about what, the Bot is thinking

**Status:** in-progress. Design sign-off is requested from a maintainer.
[#52977](https://github.com/kirodotdev/KiroCrew/issues/52977) (`tier:T3`,
parked) waits for it, as its triage says, and
[#53044](https://github.com/kirodotdev/KiroCrew/pull/53044) builds all of it. A
maintainer's approval of this document's pull request is the sign-off. Code read
at main `a4b6154a81` and at #53044's head `560a0cdccf`. Where this document and
the code differ, the code wins.

## Summary

In a Bot's chat, the caption under the typing bubble names the Bot's current
step. This document changes three things about it, and nothing else in the chat:

1. A tool step's text (the purpose the agent wrote for the call, its preamble)
   stays on screen for at least 2 s, whatever step replaces it. Only a stop or
   a compaction cuts it short.
2. When the call returns and the Bot thinks, the step stays on the caption's
   one row, marked done, and the thinking line follows it on the same row:
   `✓ <step> · Thinking… 12s`.
3. With Settings → Chat → Show Thinking Inline on (it is off by default), the
   row also shows the newest paragraph of the Bot's reasoning, masked, in the
   room left on the line: `✓ <step> · Thinking… 12s · <paragraph>`.

The transcript does not change: it still draws no thinking row and no tool row.

## Motivation

### Current state

Read at main `a4b6154a81`:

- `CrewmateLiveActivity` (`website/src/components/chat/CrewmateLiveActivity.tsx`)
  is the Bot chat's whole working indicator: the typing bubble and one caption
  row under it, `h-5` and `truncate`, mounted for the whole live turn. Its text
  is the header pill's reading (`useSlotActivity`): the open tool call's status
  label, or "Thinking…" once the call returns.
- `useHeldActivity` (`website/src/components/chat/useHeldActivity.ts`) holds
  each step for at least `HOLD_STEP_MS` (600 ms). A finished tool's label holds
  for `HOLD_BEFORE_THINKING_MS` (1500 ms), counted from when it appeared, before
  the line falls back to "Thinking…". So a step that another step replaces
  stands for 600 ms, and a call that ran longer than 1.5 s is replaced the
  moment it returns.
- The reasoning reaches the tab. The engine streams it, the gateway relays it
  as `chat_thinking`, and the store keeps it as live `thinking` rows
  (`sseThinkingChunk` in `website/src/store/chat/messages.ts`). The Bot chat
  never draws those rows (`filterCrewmateChat` in
  `website/src/components/chat/crewmateBubbles.ts`), and the caption never
  reads them.
- The caption's one-row shape comes from
  [#18238](https://github.com/kirodotdev/KiroCrew/issues/18238),
  [#18256](https://github.com/kirodotdev/KiroCrew/pull/18256) and
  [#19997](https://github.com/kirodotdev/KiroCrew/issues/19997). The
  component's header comment gives the reason: a transcript row mounting and
  unmounting on every tool step hopped the indicator up and down, so the
  caption is one fixed row whose text swaps in place.

### Problems

[#52977](https://github.com/kirodotdev/KiroCrew/issues/52977) names two.

1. **A preamble flashes by.** A step that another step replaces stands for
   600 ms. The request reports seeing a tool call's preamble "for a split
   second", then "Thinking…".
2. **"Thinking…" covers the longest phase of a turn and says nothing.**
   Measured on 2026-12-14 from the engine's event log (`messages.jsonl`) of one
   long-running Bot's session: from a tool's result to the next tool call or
   reply text, over 4,778 such gaps, the median was 7.4 s, p75 16.0 s, p90
   31.4 s and p99 112.7 s. 40% were longer than 10 s and 11% longer than 30 s.
   As that log stamps them, 96% of the session's tool calls returned in under
   1.5 s, so the hold, not the call, decides how long a step can be read. A
   person watching cannot tell a Bot that is working through a hard step from
   one that is stuck, and loses what it last said it was doing, so they
   interrupt it or wait without knowing.

The sub-agent card had the same problem, and a maintainer answered it there by
showing the sub-agent's thinking
(`docs/decisions/2026-11-23-a-sub-agent-card-shows-its-own-thinking-above-its-output.md`:
"a person watching it could not tell slow progress from a stuck run").

## Goals

- No tool step's text leaves the caption before it can be read.
- Through any thinking phase, the caption says what the Bot last said it was
  doing and how long it has been thinking. With Show Thinking Inline on, it
  also says what the Bot is thinking about.
- The transcript stays as the recorded decisions have it: no thinking row, no
  tool row.
- The header pill, ordinary chats and the Sessions page do not change.

## Non-goals

- Step rows in the transcript. That is
  [#39866](https://github.com/kirodotdev/KiroCrew/issues/39866).
- Opening the full reasoning from the caption. A follow-up, if a maintainer
  wants it.
- Any backend change, wire frame or new setting.

## Design

As built in #53044 at `560a0cdccf`.

### The hold

- A tool step stays for at least `HOLD_PREAMBLE_MS` (2000 ms) from when it
  appeared, running or done, before another step replaces it. A preamble is 5
  to 10 words. At about 4 words a second, plus a moment to notice the line
  changed, that is about 2 s. A longer hold makes a burst of calls lag further
  behind what the Bot is doing. The figure is an estimate, not a measurement.
- Thinking after a tool step replaces nothing (see the next section), so it
  shows at once. `HOLD_BEFORE_THINKING_MS` is gone.
- Every other step holds for `HOLD_STEP_MS` (600 ms), as on main. The newest
  reading wins when a hold ends, except that a tool call that started and
  finished inside a hold still gets its turn. `stopping` and `compacting` still
  swap at once, and the line is still keyed by slot.

### One row

- The caption stays main's one row: mounted for the whole live turn, one line
  (`h-5`, truncating), never taller. It shows the running step.
- While the Bot thinks after a step, the row keeps that step, dimmed, after a
  check mark, and the thinking line follows it: `✓ <step> · Thinking… 12s`.
  With no step before it (before the turn's first step, or after the Bot
  wrote text), the thinking line is the whole row.
- `Thinking…` and the count never shrink. While Show Thinking Inline is on,
  the done step keeps at most 45% of the row, so a long step label cannot push
  the count or the reasoning off the line, and the reasoning takes the rest.
  The share holds from the moment the step is done, before any reasoning
  arrives, so nothing on the row slides when a paragraph arrives or streams.
  With the setting off there is no text to make room for, and the step takes
  the room `Thinking…` and the count leave. Each part that is cut shows its
  full text as its tooltip.
- The count appears after the first second (`ThinkingElapsed`, its own
  component, so only it repaints each second).

### The reasoning text

- `currentThinking` (`website/src/components/chat/liveThought.ts`) reads the
  running turn's newest `thinking` row since its last tool call. It stops at a
  tool row, at the turn's opening row and at the previous turn's reply, so it
  never shows reasoning from before the Bot's last call or from an earlier
  turn.
- `thoughtLine` takes that trace's newest paragraph. While the newest one is
  shorter than 40 characters, it keeps the one before, so a new paragraph's
  first word does not flash. It masks credential values with
  `sanitizeLlmOutput`, the mask a tool's purpose already gets before the
  caption shows it (`website/src/hooks/websocket/chatStream.ts`), then cuts the
  line to 200 characters. CSS cuts it to the room left on the row, and the
  full text is its tooltip. It is plain text, never a link.
- `ChatPane` passes the text only while Show Thinking Inline is on
  (`!useChatSetting('collapseAllSteps')`, read live). That setting is off by
  default (`collapseAllSteps: true` in the defaults of
  `website/src/pages/chat/ChatSettings.tsx`). With it off, the thinking line
  reads only `Thinking… 12s`.
- Screen readers: the live region is still the stable wrapper. The count and
  the text are `aria-live="off"`, so "Thinking" is announced once per phase,
  not every second.

### How the line stays calm

The triage on #52977 says the chat draws no thinking rows "so the line stays
calm while steps come and go". This design keeps that:

- The caption is still one row that never changes height, and its text swaps
  in place with main's fade, so nothing above or below it moves.
- The transcript gains no row.
- By default no model text reaches the caption, only the step the Bot named and
  a count.
- With the setting on, the text is the newest paragraph only, cut to the room
  left on the row, and it moves on as the paragraph streams. The done step
  keeps its share of the row, so the step and `Thinking…` stay where they are.

## Recorded decisions this touches

- `docs/decisions/2026-10-09-crewmate-chat-draws-messages-only.md`, narrowed by
  `docs/decisions/2026-10-16-crewmate-chat-draws-the-spawn-run-card.md`,
  `docs/decisions/2026-10-17-crewmate-chat-hands-off-to-worker-sessions.md` and
  `docs/decisions/2026-12-07-a-bots-chat-draws-one-line-when-memories-are-sent-to-it.md`,
  rules what the Bot chat's transcript draws: the person's rows and the Bot's
  speech, plus one memory line. This design adds no row. It reads thinking rows
  the transcript keeps hidden.
- No decision entry and no RFC records what the caption shows. Its shape rests
  on the issues above and on the component's comments.
- This RFC reads reasoning text in the caption as drawing thinking in the
  chat, against the 2026-10-09 entry's "and nothing else". So an entry that
  narrows it for this one line, the way the 2026-12-07 entry narrowed the
  2026-10-17 entry for one row, has to land before #53044 merges. Open
  question 2 holds its proposed text.

## Exit criteria

#53044 is done when its tests show:

1. No tool step is replaced before its 2 s hold ends, and a call that started
   and returned inside a hold still gets its turn
   (`CrewmateLiveActivity.test.tsx`).
2. When a call returns, its step stays on the row marked done and the thinking
   line follows it on the same row at once. The next step takes the row back
   and the thinking line leaves it (same file).
3. The caption is one `h-5` row for the whole live turn: the same row holds a
   running step, a done step with its thinking line, and the reply's phase.
   While Show Thinking Inline is on, the done step keeps at most 45% of the
   row, before and after the reasoning arrives; with it off, the step takes
   the room `Thinking…` and the count leave, and those two never shrink (same
   file and `ChatPane.crewmate.test.tsx`).
4. With Show Thinking Inline on, reasoning chunks reach the caption as they
   stream and are never drawn as transcript rows. With it off, the default, no
   reasoning text reaches the caption, and turning it on shows the text at once
   (`ChatPane.crewmate.test.tsx`).
5. `thoughtLine` masks a password in a URL and an access key before it cuts the
   line, and `currentThinking` never reads reasoning from before the last call
   or from an earlier turn (`liveThought.test.ts`).
6. Only the steps are announced, not the count or the text
   (`CrewmateLiveActivity.test.tsx`).

## Backward compatibility

Compatible. No stored field, route, wire frame or setting changes. The design
reads an existing setting. `HOLD_BEFORE_THINKING_MS` is removed. Its readers on
main are the hook, its test and the crew-mode spec, and #53044 updates all
three. The header pill reads `useSlotActivity` directly and does not change.

## Security considerations

The reasoning text is the same text the owner's main chat already draws as
reasoning rows. What redacts it on its way to the tab depends on the owner's
credential-redaction setting, which is off by default
(`DEFAULT_REDACTION_ENABLED` in `src/kiro_crew/security/redaction_switch.py`):

- With the setting on, the turn's own stream redactor (`_thinkred` beside
  `_wsred` in `src/kiro_crew/dashboard/chat_turn/turn_entry.py`) redacts every
  reasoning frame for every reader.
- With the setting off, that redactor stands down inside the chat turn's output
  seam (`output_seam(CHAT)` in `src/kiro_crew/dashboard/chat_runner.py`), so the
  owner reads the reasoning as written. A reader who is not the owner gets each
  `chat_thinking` slice through the per-socket streaming redactor in
  `src/kiro_crew/dashboard/redaction_audience.py` (`for_socket`,
  `_streamed_frame`), which runs only while the setting is off. Once the setting
  is on, a stream that began while it was off stays on that redactor until the
  slot's `chat_done`.

Whatever the setting, the caption masks credential values with
`sanitizeLlmOutput` before the cut, so a cut cannot leave part of a credential
the mask no longer recognises. It is drawn as plain text.

## Risks

- **Less room for a long step once it is done.** With Show Thinking Inline
  on, the done step keeps at most 45% of the row, so a long preamble is cut
  sooner than while its call ran. It stood in full for at least 2 s while the
  call ran, and its full text is its tooltip. With the setting off, a step too
  long for the row gives up a little room when the count first shows and when
  the count gains a character, so `Thinking…` moves left by that much.
- **Model text on a calm surface.** With the setting on, the line shows the
  model's own words mid-thought, which can read as half a sentence. It shows
  only the newest paragraph, and only to people who chose to see reasoning
  inline.
- **Known limits, each marked `shortcut:` in `useHeldActivity.ts`.** While a
  newer call waits out an older step's hold, the thinking line after the older
  step can already show reasoning about the newer call's result, for under
  2 s. A reading carries no call id, so a call with the same label as the step
  on screen counts as that step, and its count starts from the earlier call's
  return. A call that starts and returns within one animation frame of a
  background slot never reaches the hook, so its preamble is not shown.
- **The count is this tab's view.** A pane opened in the middle of a thinking
  phase counts from when it opened.

## Alternatives considered

- **No change.** The longest phase of a turn keeps saying a bare "Thinking…".
- **A longer hold alone.** It fixes the flash and still says nothing while the
  Bot thinks.
- **Step rows in the transcript**
  ([#39866](https://github.com/kirodotdev/KiroCrew/issues/39866), parked). The
  transcript would gain rows the decisions above keep out, and the indicator
  would hop with every step, which is the reason the caption exists.
- **A second row under the done step**, folded to no height while it is
  empty, as #53044 built it through `1b84dbef1d`. A long step label never
  crowds the count, but the row opens and folds on every tool round trip, so
  the rows above it move up and back each time, against the crew-mode spec's
  rule that the caption is one fixed-height row. The First Principles review
  of #53044 blocked it on that rule.
- **One row with the step and the text sharing the room by length.** As the
  text streams, the step would give up room with each word and `Thinking…`
  would slide along the row. A fixed share for the step keeps both still.
- **The same 45% share with the setting off.** Nothing would move as the count
  grows, but a long done step would be cut at 45% with the rest of the row
  empty, room kept for text the setting never shows.
- **Dropping the done step from the row.** It loses what the Bot last said it
  was doing, which #52977 asks to keep.
- **Two rows held for the whole turn.** Nothing moves within a turn, but an
  empty row sits under every running step. iamwhatever asked in
  [the review of #53044](https://github.com/kirodotdev/KiroCrew/pull/53044#issuecomment-7739488637)
  that the row take no room when it is empty.
- **Reasoning text on by default.** The same review asked that it follow the
  main chat's choice for thinking rows, so it follows Show Thinking Inline.
- **A short summary written by a model.** A model call per thinking phase,
  more delay, and a backend change.

## Open questions

For the maintainer who signs off:

1. **The gate.** Should the reasoning text follow Show Thinking Inline (as
   built), or never show in a Bot chat, leaving the done step and the count?
2. **The record.** This RFC reads reasoning text in the caption as drawing
   thinking in the Bot chat, which the 2026-10-09 entry's "and nothing else"
   rules out. An entry that narrows it for the caption's thinking line has to
   land on main before #53044 merges. Under rules 3 and 4 of
   `docs/decisions/README.md` this pull request cannot add it: a maintainer
   writes the entry or restates the decision on the pull request that adds it,
   and it ships in a pull request of its own, which lands on a maintainer's
   override of the `recorded-decisions-are-not-regressions` rule. Which
   maintainer records it? Proposed text, as
   `YYYY-MM-DD-a-bots-chat-caption-shows-its-reasoning-while-show-thinking-inline-is-on.md`:

   ```
   # A Bot chat's caption shows the newest paragraph of its reasoning while Show Thinking Inline is on

   Decided by: <maintainer name> (maintainer, @<handle>)
   Date: <YYYY-MM-DD, the day of the decision>
   Supersedes: 2026-10-09-crewmate-chat-draws-messages-only.md (in part, for the live caption's thinking line only: its "and nothing else" no longer covers that line; every other rule of it, and of the entries that amend it, stands)

   ## Decision

   While a Bot's turn runs, the thinking line of the caption under its typing bubble shows the newest paragraph of the Bot's reasoning, on one line with credential values masked, only while Settings → Chat → Show Thinking Inline is on; with the setting off the line reads only "Thinking…" and the seconds, and the transcript still draws no thinking row.

   ## Why

   - A Bot's longest phase read a bare "Thinking…", so a person could not tell a Bot working through a hard step from a stuck one (#52977).
   - The text follows the main chat's own choice for reasoning rows, and the transcript gains no row.

   ## Evidence

   - <the maintainer's comment restating this decision on the pull request that adds this entry>
   - https://github.com/kirodotdev/KiroCrew/pull/54044 -- docs/request-for-change/rfc-bot-chat-thinking-caption.md, the design.
   - https://github.com/kirodotdev/KiroCrew/pull/53044 -- the change that applies it.
   - https://github.com/kirodotdev/KiroCrew/issues/52977 -- the request.
   ```

   The 2026-10-16 and 2026-10-17 entries carry the 2026-10-09 rule forward, so
   the maintainer may name 2026-10-17 in `Supersedes:` instead, the entry that
   carries it now, as the 2026-12-07 entry did.
