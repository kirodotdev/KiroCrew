---
title: Fold quiet background-wake replies once a newer reply from the same source supersedes them
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `f1fbce8662`, a cron, auto-nudge, monitor or heartbeat turn that ended with `nothing_to_do` always draws at full height; the grouping hides only superseded steer rows and a fan-out's interim replies. Proposes folding such a quiet, short turn into a one-line stub once a newer ended turn from the same source exists, display only."
status: draft
author: CTTY (drafted with an agent session)
created: 2026-12-29
last-audited: 2026-12-29
audited-at: f1fbce8662
doc-pr: 62095
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Fold quiet background-wake replies once a newer reply supersedes them

Status: draft. Nothing is built and this document changes no code. Code references name a file and a symbol in it, read at `f1fbce8662`.

## Summary

A chat that a cron job, a monitor or an auto-nudge loop wakes many times fills with short turns that say nothing new: a line of narration ("Checking PR #123..."), a folded tool call or two, and an end with `nothing_to_do`. Each one keeps its full height. The turn that matters, the one that found something, sits among dozens that did not.

This RFC proposes a display-only rule in the transcript grouping: a **quiet** turn from a **background wake** folds into a one-line stub once a **newer ended turn from the same wake source** exists in the same chat. A turn is quiet only when the agent itself ended it with `nothing_to_do`, and its text is short. Nothing is deleted or rewritten. The stub opens with one click. Anything that needs the person (a question, an approval, an error, a file change, an artifact) never folds.

## Motivation

### Example

A person asks the agent to babysit a pull request overnight. A monitor wakes the chat every 10 minutes. By morning the chat holds 40 monitor turns. 38 of them look like this: the agent reads the PR state the wake message carries, writes one line and ends with `nothing_to_do`:

> Checking PR #123: CI is still running.

The 39th reply says a check failed and the agent pushed a fix. The 40th says CI is green. Both are real replies, so neither folds. With this rule the 38 quiet turns become one stub above the 39th: `PR #123 monitor · 38 quiet checks · 23:10-05:20`. The person reads two replies instead of scrolling past 38.

### What main does today

- The grouping already hides one kind of superseded row: a steer the turn never took, once its own queued turn wrote a fresh copy (`isSupersededSteerRow` in `website/src/pages/chat/groupDisplayItems.ts`, applied in phase 1 through `isHiddenSupersededSteer`).
- It already folds whole regions in one case: the per-completion replies of a sub-agent fan-out, once the synthesis turn restates them (`foldInterimRegion`, drawn by the `interim` value of `FoldMode` in `website/src/pages/chat/TurnBlock.tsx`). A region that holds a cron, webhook or other foreign row is not folded (`FOREIGN_INJECT_KINDS`, `isForeignInjection`).
- Wake turns outside a fan-out are never folded. Each wake opens its own display turn (`opensDisplayTurn`). A quiet turn always holds its `nothing_to_do` tool row, so `flushTurn` already wraps it as one `turn` item (`hasToolStep`); the fold works on those items.
- [rfc-agent-started-turns.md](rfc-agent-started-turns.md) (`partial`) makes a turn the agent starts on its own show as its own reply. On main, the background-tasks preview also gives such a turn a divider (the `wake` field `flushTurn` sets, `wakeOrigin` in `website/src/pages/chat/backgroundTasks/wakeRows.ts`). Both show wake turns; neither folds them.
- [rfc-crewmate-heartbeat.md](rfc-crewmate-heartbeat.md) (§ 3.2, A wake) says the gateway "does not fold or hide what a wake writes" and leaves hiding a wake's narration for later, as a rule applied when the chat draws rows, not a rewrite of stored rows. This RFC proposes that rule for the sources in the table below.

## Wake sources in scope

Every wake writes an opener row before its turn. The fold reads only these persisted fields.

| Source | Opener row | Fields that name the source | Written by |
|---|---|---|---|
| Cron job | `inject` | `meta.injectKind = "cron"`, `meta.cronLabel` | `origin_row` in `src/kiro_crew/dashboard/session_deliver.py`; the queued drain in `src/kiro_crew/dashboard/chat_turn/queue_drain.py` |
| Auto-nudge loop | `nudge` | `meta.nudge = {cycle, loop_id}` | `automation()` and `origin_row` in `session_deliver.py` |
| Monitor | `nudge` | as above, plus `meta.monitor = {id, fingerprint, classification}`, where `id` is the loop's id | `_append_nudge` in `src/kiro_crew/slack/gateway_runtime/nudge_dashboard_fire.py` |
| Heartbeat | `inject` | `meta.injectKind = "heartbeat"` | `GATEWAY_PROMPT_INJECT_KINDS` in `src/kiro_crew/dashboard/chat_utils_injected_rows.py` |

The **source key** is `cron:<cronLabel>`, `loop:<loop_id>` (a monitor's `meta.monitor.id` is its loop id, so a monitor and its loop share one key), or `heartbeat`. Heartbeat rows carry no task label, so every heartbeat task in one chat shares the key (open question 6). A row missing the field its key needs has no key and never folds.

Out of scope for the first PR, each for a reason:

- **Webhook calls** (`injectKind = "webhook"`, `meta.webhookLabel`): the opener is a program's own message, which is content.
- **Sub-agent completions** (`subagent` rows): each one is a result card that nothing outside a fan-out restates. [rfc-subagent-wakes.md](rfc-subagent-wakes.md) also changes when these turns start.
- **Resource wakes** and agent-started check-ins (`meta.origin.reason = "check_in"` on an assistant row, not an opener).
- **Steered wakes** (`meta.steer`): they belong to the running turn (`opensRunTurn`), and a resource steer is caught by `isResourceSteerNudge`.

## Goals

- A quiet, superseded wake turn takes one line instead of its full height.
- The newest turn of each source always shows in full, and so does every turn that wrote a real reply.
- Nothing is lost: stored rows, search, export, the model's context and channel mirrors are unchanged.
- No new setting and no new stored field.

## Non-goals

- Guessing from text whether a reply is news. The agent's own `nothing_to_do` is the signal.
- Changing what a wake writes, or what a cron or monitor delivers.
- Folding replies to a person's own prompts.
- The app-sdk `ChatMessageList`, which keeps its own grouping (see the `hasToolStep` comment). It can adopt the rule later through the shared predicate.

## Design

### 1. Which turns fold

A display turn folds when all of these hold:

1. **It is a wake turn.** Its opener is a row from the table above and has a source key.
2. **It is quiet.** Its last tool row is a quiet end: the `nothing_to_do` tool row with `meta.ends_turn` (`isQuietEndRow` in `website/src/store/chat/selectors.ts`). A refused call carries no `ends_turn`, so it is not a quiet end. A row after the quiet end other than a reasoning row (a notice, say) leaves the turn unfolded.
3. **It only read.** Every other tool row in it is a read: its ACP tool kind (`meta.kind`, which `ToolCallLine.tsx` reads as `toolKind`) is `read`, `search`, `fetch` or `think`. A shell command (`execute`), an edit, a delete, a move or an unknown kind keeps the turn unfolded, so a turn that pushed a fix or posted a comment and then ended quietly stays in full.
4. **Its text is short.** All its reply text, measured as `substantiveLength` in `TurnBlock.tsx` measures it, is at most 280 characters, with no fenced code block and no markdown table. This guards against an agent that wrote a full report and then ended quietly. `substantiveLength` is private today; the implementation moves it to a shared module.
5. **It is superseded.** A later wake turn with the same source key is in the same message list and has ended: it has a reply that `isTurnEnd` accepts, a `turn_end` mark (`endsRunTurn`), or a quiet end. A newer turn still running supersedes nothing yet.
6. **It is complete,** and it is not inside a fan-out region the synthesis fold already handles.

Only the same source supersedes. A newer cron turn does not fold an older monitor turn, and a person's own turn folds nothing.

A turn that ends in an error is never quiet, so it never folds, and since it never ends by these tests it supersedes nothing. A later ended turn of the same source can still fold quiet turns before it; the errored turn stays in full between them and splits the stub.

A notify-only cron writes its opener and starts no agent turn, so it has no quiet end and never folds.

### 2. What never folds

A wake turn stays exactly as today when any row in it is one of these:

| Row in the turn | How it is read |
|---|---|
| An approval | a `permission` row (phase 1 drops these for the approval bar, so the check reads the raw message list) |
| A question card | an `ask_question` tool row |
| An error, a stop or a notice | `isTurnStatusRow` (an error, or a system notice such as a compaction or reload), or `isStopEvent` |
| A harness advisory | `isHarnessAdvisoryRow` (a hook's block reason) |
| A file change | an assistant row with `meta.file_changes` (`isHiddenInvisibleAssistantRow` in `website/src/utils/invisibleText.ts` reads it) |
| An artifact or widget | an `<mcwidget>` in reply text, or an artifact tool row |
| Choices or a kept report | an option marker (`findOptionMarkers` in `website/src/app-sdk/protocol/optionMarker.ts`), or `<!-- keep-visible -->` |
| A person in the turn | a `user` or `nudge` steer (`meta.steer`), or a queued bubble (`meta.queuedBubble`, `meta.queuedEntryId`) |

Read tool rows (a file read, a search, a fetch) do not block the fold: TurnBlock already folds them inside the turn, and a patrol that reads something and finds nothing is the case this RFC is for. Shell commands do block it in the first PR, even read-only ones such as `gh pr view` (open question 2).

### 3. How a fold looks

Grouping emits one new display item, `wakeFold`, holding the folded turns. Folded turns next to each other with the same source key merge into one item. Anything drawn between them (a person's turn, another source, a real reply) starts a new item.

Closed, the item draws one line: the source's label (`meta.cronLabel`, or the nudge chip's loop label), a plural-aware count, and the time span, for example `nightly patrol · 7 quiet checks · 02:10-03:40`. A single quiet turn also folds: it still saves its narration and tool group.

Open, it draws its turns exactly as they draw today, with a "Hide" control at the top.

### 4. How to unfold

- Click, Enter or Space on the stub opens it. The open state is kept per item in the component, keyed by its first opener row's `meta.mid`, or by that row's `ts` while a live row has no `mid` yet, and is not stored.
- A fold the person opened stays open when a newer turn of the same source lands, until the chat is reloaded.
- A folded row never takes focus. If the focused row would fold, it stays drawn until focus leaves, as TurnBlock already does for a focused row.
- Anything that scrolls to a row by its index (a search hit, a link to a message, the jump to a pending card, the display-index maps the virtualizer reads) must open the fold that holds the row first. The implementation PR lists every such caller and tests each.
- The collapse-all mode is independent: it still folds steps inside the turns a person opens.

### 5. Accessibility

- The stub and the "Hide" control are `<button>` elements with `aria-expanded`. The stub's accessible name says the count and source, for example "7 quiet checks from nightly patrol, folded".
- Closed, the folded rows are not rendered, so a screen reader and Tab skip them. Focus stays on the button after a toggle.
- A fold that closes is not announced (no `aria-live`): it only removes rows the agent marked as not for the person.
- Motion uses the same classes as TurnBlock's fold (`transition-[grid-template-rows,opacity]` with `motion-reduce:transition-none`), so reduced motion cuts to the end state.
- The stub uses the theme's muted text colour, at the contrast of today's cron and nudge chips.

### 6. Cost

The rule adds two O(N) steps to `groupDisplayItems`, and no work per render:

- Phase 1 already visits every message. It also records, in one array, how many `permission` rows come before each index, so a turn's never-fold check reads its approvals by its first and last index.
- After phase 2 has cut the turns, one reverse walk over the turn list marks each wake turn superseded when a later ended turn of its key was already seen, and merges adjacent folded turns into `wakeFold` items. That walk is over turns, not rows.

The memo stays keyed on `messages` alone.

Folding depends on later rows: a new cron turn changes how an earlier turn draws. The reconcile's purity rule (the comment above `sameTurnItem`) requires every field of a display item to be a function of its own rows. So `sameDisplayItem` gets a `wakeFold` arm that compares each folded turn's rows, indices and `complete`, as its `turn` arm does. The stub's label, count and span are computed from those rows only.

A bounded history page, or a fork that cuts off the newer turn, simply draws the older one in full: the same degrade `isHiddenSupersededSteer` uses.

## Security and data

Display only. No stored row, field or API changes, and no migration. The model's context, export, chat search, Slack and other channel mirrors read the stored rows and are unchanged. The fold reads fields the gateway writes. The only agent-controlled input is the decision to end with `nothing_to_do`, which the agent already uses to say a wake has nothing for the person; reply text can only keep a turn unfolded.

## Rollout and tests

One PR, on by default, with no setting. The change is display only, one click opens any fold, and a revert removes it. If maintainers want a trial first, the PR can ship behind a Feature Preview of its own; it should not reuse the background-tasks preview, which belongs to another feature.

Tests, in `website/src/test`:

- Grouping: three quiet cron turns fold the first two into one item; the third shows. A still-running third turn folds nothing.
- A turn with a real reply between quiet turns splits the fold and stays in full.
- One test per never-fold row in the table above, one for a refused `nothing_to_do`, and one for a quiet turn that ran a shell command.
- Two sources interleaved fold separately; a person's turn between two folds splits them.
- A quiet turn with long text, a code block or a table stays unfolded.
- A window that ends before the newer turn folds nothing.
- Reconcile: a new turn that changes an earlier fold produces a new `wakeFold` item.
- Render: `aria-expanded`, the accessible name, keyboard toggle, focus after toggle, and a jump to a row inside a fold.

## Alternatives considered

- **Fold any short superseded reply.** Simpler, but "a check failed, I pushed a fix" is short and would fold under "CI is green". Length alone cannot tell news from noise.
- **Fold on any newer reply in the chat.** An unrelated later reply would hide the last word of a monitor that has not run since.
- **Do not write quiet turns.** The heartbeat prompt already asks for a silent end, but narration before a tool call still shows, and a prompt cannot fold yesterday's rows.
- **Delete or rewrite stored rows.** Loses history and the model's own record, and breaks export and search.
- **A chat setting to turn folding off.** One click opens any fold, and the never-fold table keeps everything that needs the person in view, so a setting would cost more than it saves.

## Open questions

1. Should a short reply that repeats the newer turn's text word for word also count as quiet, for agents that answer "No change." instead of calling `nothing_to_do`?
2. Should a shell command the sandbox already classifies as read-only (such as `gh pr view`) count as a read? Many patrols use one, so the first PR folds less than it could.
3. Is 280 characters the right cap for narration in a quiet turn?
4. Should webhook calls and resource wakes join the table in a later PR, and with which quiet signal?
5. When a fold closes above the viewport while the person reads, should the scroll anchor stay on the row in view? The synthesis fold already reshapes rows above the viewport today, so the implementation PR should check that both behave the same.
6. Can one chat receive several heartbeat tasks? If so, the heartbeat key needs a task label on the row.
