/**
 * crewmateBubbles — how a crewmate's chat renders (Members page, member-mode
 * slots only; ordinary chats never route through this module).
 *
 * Two rules live here, and ONLY here, so every surface that draws a crewmate's
 * messages (the chat today, a reply thread's footer later) reads the same
 * answer:
 *
 * 1. WHAT SHOWS. A crewmate's chat shows only what the crewmate says to the
 *    user, plus the user's own messages. The machinery a member-mode slot
 *    accumulates — `[auto-nudge cycle N]` turns, `[Cron notification …]` and
 *    `[Subagent completion event]` envelopes, tool-call rows, reasoning
 *    bursts, and the say-nothing rows a quiet patrol ends on — is filtered at
 *    RENDER time by `filterCrewmateChat`. Nothing is deleted: the rows stay in
 *    the slot's transcript and the Work log reads them from there — the turn
 *    in flight included. What the crewmate is doing RIGHT NOW is not a
 *    transcript row at all but ONE status line beside the working indicator
 *    (`CrewmateLiveActivity`, fed by the DM header pill's own reading,
 *    `useSlotActivity`), so the reader sees the current step, never the list
 *    of steps (#18238). A line that swaps its text in place is also what keeps
 *    the indicator still: rows mounting and unmounting above it made the ghost
 *    hop on every step.
 *
 * 2. HOW A RUN LOOKS. Consecutive messages from the crewmate form a run: one
 *    bubble per message, grouped corners on the run's (left) side, and NO
 *    author line (no avatar, name or time row) -- the DM header already names
 *    the one speaker besides the user. A run is ONE TURN's
 *    bubbles (RFC screen 05): it breaks on a user message, on any other drawn
 *    row, and at a turn boundary the unfiltered transcript carries (a patrol
 *    wake or an envelope between two replies). `crewmateRunPosition`
 *    stamps each message's place in its run; `crewmateBubbleClass` turns that
 *    into the corner utilities. Right-side corners are always full.
 *
 * Both are pure functions over the transcript so they can be unit-tested and
 * reused by a reply-thread footer without dragging the pane along.
 */
import { isWorkflowCompletionMessage } from '../../lib/workflowCompletion'
import { isSubagentCompletionMessage } from '../../lib/subagentCompletion'
import { isRecoveryInjection, REASONING_ROLES } from '../../pages/chat/groupDisplayItems'
import { isPendingTransientNotice, isProgramWakeFailed } from '../../pages/chat/gatewayNotice'
import type { ChatMessage } from '../../types'
import { isRetryNotice } from '../../lib/retryNotice'
import { isStatusRow } from '../../app-sdk/protocol'
import { isHiddenInvisibleAssistantRow } from '../../utils/invisibleText'

/** Where a message sits in a run of consecutive crewmate messages. */
export type CrewmateRunPosition = 'single' | 'start' | 'cont' | 'end'

/** Rows that may sit between two of the crewmate's messages without ending the
 *  turn: the turn's own machinery (tool calls, thinking, the wire-only `done`)
 *  and state rows a run reads past. A user message, a patrol wake (`nudge`), an
 *  injected envelope (`inject`, `subagent`) or a cron notification opens a NEW
 *  turn, so the crewmate's next message opens a new run (RFC screen 05:
 *  "consecutive bubbles from one turn" group their corners). */
const WITHIN_TURN_ROLES: ReadonlySet<string> = new Set([
  'tool', 'tool_call', 'tool_result', 'thinking', 'done', 'system', 'queued', 'permission', 'elicitation', 'streaming',
])

/** Roles that are the crewmate's own machinery: the transcript keeps them, the
 *  chat does not draw them. `tool_call` / `tool_result` are the SDK's
 *  lifecycle spellings of a tool row; `done` is the turn-end marker, which no
 *  surface draws — left in, an all-machinery transcript would count as
 *  non-empty and the crewmate's empty hint would never show. */
const MACHINERY_ROLES: ReadonlySet<string> = new Set([
  'nudge', 'inject', 'subagent', 'tool', 'tool_call', 'tool_result', 'thinking', 'done',
  ...REASONING_ROLES,
])

/** A turn's progress rows: tool calls (the Tool: line and its hidden Approved: / Refused:
 *  siblings) and thinking. Never drawn in the chat; a run reads past them. */
const PROGRESS_ROLES: ReadonlySet<string> = new Set(['tool', ...REASONING_ROLES])

/** The stop card travels under `system`; every other `system` row is state
 *  no surface draws. */
function isStopCard(m: ChatMessage): boolean {
  return m.kind === 'stop_event' || m.meta?.kind === 'stop_event'
}

/** Rows that carry state, not a message, and never draw on any surface. A run
 *  reads THROUGH them: a resolved approval between two of the crewmate's
 *  messages does not split its corner grouping in two. The stop card is the exception
 *  among `system` rows: it IS drawn (the user pressed Stop and sees the card),
 *  so it is a boundary like an error row, not state the run reads past. */
function isRunTransparent(m: ChatMessage): boolean {
  // A turn's progress rows are its own machinery: the run, its corners and
  // its footer read past them, running or settled alike.
  if (PROGRESS_ROLES.has(m.role)) return true
  if (m.role === 'permission') return !!m.meta?.resolved
  if (isStopCard(m)) return false
  return m.role === 'system' || m.role === 'done' || m.role === 'queued'
}

/** The crewmate speaking: an assistant row with visible words, or the live
 *  streaming row. A say-nothing assistant row (the bare U+200B a quiet patrol
 *  ends on) is not speech, and neither is a row the gateway wrote under the
 *  assistant role (`isStatusRow`: a system notice, an injected workflow
 *  completion, a sub-agent completion envelope). Together with the user's own rows this is the twin of the
 *  backend's `is_speech_row` (`dashboard/system_notices.py`), which decides
 *  what the Crew Members roster quotes; the two are pinned to one verdict per
 *  row by `test/fixtures/crewmate_speech_rows.json`, read by both test suites. */
export function isCrewmateSpeech(m: ChatMessage): boolean {
  if (m.role === 'streaming') return true
  if (m.role !== 'assistant') return false
  // This chat draws neither file chips nor the Steered chip, so a row whose
  // only content is one of those (a quiet turn that only wrote files, a reply
  // that is only a steering note) says nothing here.
  return !isHiddenInvisibleAssistantRow(m, { fileChips: false, steerChip: false }) && !isStatusRow(m)
}

/** Whether a row is drawn in a crewmate's chat at all. */
export function isCrewmateChatRow(m: ChatMessage): boolean {
  if (MACHINERY_ROLES.has(m.role)) return false
  if (m.role === 'assistant') return isCrewmateSpeech(m)
  // A stop card records the person's own Stop press, so it stays drawn.
  if (m.role === 'system') return isStopCard(m)
  // Runtime notices belong to Sessions, not the conversation with a person
  // (docs/decisions/2026-10-09-crewmate-chat-draws-messages-only.md). A
  // pinned-memory notice is one too, though it is written as a card.
  if (m.role === 'notice' || isPinnedMemoryNotice(m)) return false
  // The transient-5xx ladder writes its progress under the `error` role
  // (`meta.notice = transient_retrying | transient_resuming`). A pending link
  // is a runtime notice in all but role — the gateway has already re-queued
  // the turn — so the same decision drops it; on a patroller it otherwise
  // stacks one "Connection restored" card per retried wake. The terminal
  // give-up keeps drawing: it is the one shape the person must act on (the red
  // ErrorCard with its Continue affordance). Every other error row stays.
  if (m.role === 'error') return !isPendingTransientNotice(m)
  // A pending approval is the approval surface and stays; a RESOLVED one draws
  // nothing (its renderer returns null) and must not count as content — kept,
  // it would hide the quiet hint behind a blank chat. Same rule `isRunTransparent`
  // applies when a run reads past it.
  if (m.role === 'permission') return !m.meta?.resolved
  // Old scrollback persisted the sub-agent completion envelope under the user
  // role; it is machinery there too (the backend twin judges it by content).
  if (isSubagentCompletionMessage(m)) return false
  return true
}

/** Drops each "retrying…" row (`isRetryNotice`) of a program wake that then failed: that
 *  retry was taken off the queue, and the failure line below says so. Read upward from the
 *  failure line over the unfiltered rows, to where the wake began: a reply, the person's
 *  message, a stop card, another failure, or a wake of another kind. A retry above that is
 *  another turn's and stays. Same array identity back when nothing was dropped. */
export function withoutFailedWakeRetries(messages: ChatMessage[]): ChatMessage[] {
  const ended = new Set<ChatMessage>()
  messages.forEach((line, at) => {
    if (!isProgramWakeFailed(line)) return
    for (let i = at - 1; i >= 0; i -= 1) {
      const m = messages[i]
      if (isRetryNotice(m)) ended.add(m)
      else if (bordersWake(m)) break
    }
  })
  return ended.size ? messages.filter(m => !ended.has(m)) : messages
}

/** A row that is not part of the program wake that failed below it. */
function bordersWake(m: ChatMessage): boolean {
  if (m.role === 'assistant') return !isStatusRow(m)
  if (m.role === 'inject') return !isRecoveryInjection(m)
  return ['streaming', 'user', 'error', 'nudge', 'subagent', 'done'].includes(m.role) || isStopCard(m)
}

/** The rows a crewmate's chat draws, in transcript order. Same array identity
 *  back when nothing was dropped, so a memo on the result stays stable. */
export function filterCrewmateChat(messages: ChatMessage[]): ChatMessage[] {
  const kept = withoutFailedWakeRetries(messages).filter(isCrewmateChatRow)
  return kept.length === messages.length ? messages : kept
}

/** A crewmate's chat has no queue card: a message the gateway parked for the
 *  next turn is still just the person's message, so it is drawn as their own
 *  bubble WHERE IT WAS SENT until the drain replaces it with the real user row
 *  -- iMessage order: whatever arrives after it (a reply to an earlier message
 *  included) draws below it. `all` is the slot's rows in store order, queued
 *  rows in place; `queued` is the queued rows this chat draws (the interactive
 *  ones), every other queued row is dropped. A queued entry whose send already
 *  has its row -- a steer the turn did not take, requeued for the next one --
 *  is that same message, so it draws no second bubble. An injected entry (a
 *  cron notification, an MCP-App message, a requeued work-ledger wake) is not
 *  the person's speech either:
 *  its drained row is machinery this chat hides, so it draws no bubble. Same
 *  array identity back when `all` holds no queued row. */
export function withQueuedAsBubbles(all: ChatMessage[], queued: ChatMessage[]): ChatMessage[] {
  if (!all.some(m => m.role === 'queued')) return all
  const drawn = new Set(queued)
  const shown = new Set(all.filter(m => m.role === 'user' && m.meta?.sendId).map(m => m.meta?.sendId))
  const out: ChatMessage[] = []
  for (const m of all) {
    if (m.role !== 'queued') { out.push(m); continue }
    if (!drawn.has(m) || isInjectedQueued(m) || (m.meta?.sendId && shown.has(m.meta.sendId))) continue
    out.push({ ...m, role: 'user', cls: 'msg msg-u', meta: { ...m.meta, queuedBubble: true } })
  }
  return out
}

/** A queued row the gateway injected rather than the person typed. Read from
 *  the structured tags the server writes at enqueue time, never from the text:
 *  the live row carries its `cls` labels (`cronLabel`, `appLabel`), the queue
 *  hydration carries the entry's `kind` (`queue.ts`). A requeued automation
 *  steer carries `automationSteer` on both. The person's own send has none of
 *  them, matching the backend's kind-only `is_system_injection_item`. */
function isInjectedQueued(m: ChatMessage): boolean {
  const meta = m.meta
  return !!(meta?.kind || meta?.cronLabel || meta?.appLabel || meta?.injectKind || meta?.automationSteer)
}

/** Whether the person's send `sendId` is still waiting on the crewmate: its
 *  row (sent, queued or drained) is in `all` (the slot's rows in store order),
 *  its delivery is not in doubt, and nothing has answered it yet -- no
 *  assistant row after it (speech, or the say-nothing row a quiet turn ends
 *  on), no error, no stop card, no pending approval and no change card. A
 *  PENDING link of the transient-5xx ladder (`isPendingTransientNotice`) is
 *  not an answer: the turn is already re-queued and `isCrewmateChatRow` hides
 *  the card, so the typing bubble is the one sign the crewmate is still
 *  working; only the ladder's give-up (a drawn error) ends the wait. While
 *  this holds the chat shows its typing bubble even before the turn that will
 *  answer is running: a live turn alone starts seconds after the send when the
 *  send was queued or interrupted and requeued. A refused send's bubble is
 *  gone, so it waits on nothing. */
export function awaitingCrewmateReply(all: ChatMessage[], sendId: string | undefined): boolean {
  if (!sendId) return false
  let i = all.length - 1
  for (; i >= 0; i -= 1) {
    const m = all[i]
    if ((m.role === 'user' || m.role === 'queued') && m.meta?.sendId === sendId) break
  }
  if (i < 0 || all[i].meta?.deliveryUnconfirmed) return false
  for (let j = i + 1; j < all.length; j += 1) {
    const m = all[j]
    if (isPendingTransientNotice(m) || isPinnedMemoryNotice(m)) continue
    if (m.role === 'assistant' || m.role === 'error' || m.role === CARD_ROW_ROLE || isStopCard(m)) return false
    if (m.role === 'permission' && !m.meta?.resolved) return false
  }
  return true
}

/** Nearest row in `dir` that is not run-transparent, or undefined at an end. */
function neighbour(messages: ChatMessage[], index: number, dir: -1 | 1): ChatMessage | undefined {
  for (let j = index + dir; j >= 0 && j < messages.length; j += dir) {
    if (!isRunTransparent(messages[j])) return messages[j]
  }
  return undefined
}

/** Two adjacent drawn crewmate messages are one run only when they belong to
 *  ONE turn. The drawn list has already lost the turn boundaries — a patrol
 *  wake or an envelope between two replies is filtered out — so the boundary
 *  is read from the UNFILTERED transcript when the caller passes it: any row
 *  between the two that is not the turn's own machinery ends the turn. Without
 *  a transcript (a host that has none) adjacency in the drawn list is the rule.
 *  A change card or guide offer (`card` rows) is the crewmate's own proposal,
 *  so it joins the run like a message, grouped with the reply that explains it
 *  instead of floating between two speakers. */
function chained(
  a: ChatMessage | undefined,
  b: ChatMessage | undefined,
  transcript: ChatMessage[] | undefined,
): boolean {
  if (!a || !b || !isRunMember(a) || !isRunMember(b)) return false
  if (!transcript) return true
  const ia = transcript.indexOf(a)
  const ib = transcript.indexOf(b)
  if (ia < 0 || ib < 0) return true
  const [lo, hi] = ia < ib ? [ia, ib] : [ib, ia]
  for (let k = lo + 1; k < hi; k += 1) {
    const between = transcript[k]
    if (isTurnEnvelope(between)) return false
    if (between.role === 'assistant' || WITHIN_TURN_ROLES.has(between.role)) continue
    return false
  }
  return true
}

/** The `card` role a change card or guide offer is written under
 *  (cards/ConversationCard's CARD_ROLE, restated to keep this module free of
 *  the card store's imports). */
const CARD_ROW_ROLE = 'card'

/** The pinned-memory changes the crewmate made on purpose. Drawn here like a
 *  saved lesson: the person asked for the pin and needs to see it landed. */
const PINNED_BY_CREWMATE: ReadonlySet<unknown> = new Set(['pinned', 'unpinned'])

/** A pinned-memory notice (`chat_cards.pinned_memory_card` with a status other
 *  than a pin or an unpin: a memory deleted, replaced or expired). It is the
 *  runtime talking, so this chat treats it as a notice. */
function isPinnedMemoryNotice(m: ChatMessage): boolean {
  const card = m.meta?.card as { surface?: unknown; status?: unknown } | undefined
  return m.role === CARD_ROW_ROLE && card?.surface === 'pinned' && !PINNED_BY_CREWMATE.has(card.status)
}

/** A row that belongs to the crewmate's run: its speech, or its own proposal. */
function isRunMember(m: ChatMessage): boolean {
  return isCrewmateSpeech(m) || (m.role === CARD_ROW_ROLE && !isPinnedMemoryNotice(m))
}

/** A completion envelope is a turn boundary WHATEVER role carries it: a
 *  workflow or sub-agent result lands under `assistant` (the gateway writes it
 *  there) and wakes a follow-up turn, so the reply after it is a new run even
 *  though the row itself is filtered out. Checked BEFORE the assistant
 *  pass-through, which is for the turn's own invisible rows and notices. */
function isTurnEnvelope(m: ChatMessage): boolean {
  return isWorkflowCompletionMessage(m) || isSubagentCompletionMessage(m)
}

/**
 * Position of `messages[index]` — which must be a crewmate speech row — within
 * its run. `messages` is the list the chat draws (already filtered), so the
 * neighbours are the rows drawn next to it; `transcript` is the unfiltered
 * list the pane filtered from, which still carries the turn boundaries.
 */
export function crewmateRunPosition(
  messages: ChatMessage[],
  index: number,
  transcript?: ChatMessage[],
): CrewmateRunPosition {
  const m = messages[index]
  const first = !chained(neighbour(messages, index, -1), m, transcript)
  const last = !chained(m, neighbour(messages, index, 1), transcript)
  if (first && last) return 'single'
  if (first) return 'start'
  if (last) return 'end'
  return 'cont'
}

/** True for the message that opens a run (its top-left corner is full). */
export function opensCrewmateRun(pos: CrewmateRunPosition): boolean {
  return pos === 'single' || pos === 'start'
}

/**
 * The corner rule for a left-aligned run, as Tailwind utilities: single = all
 * four corners full; first = bottom-left small; middle = top-left and
 * bottom-left small; last = top-left small. Right corners stay full. The
 * per-corner utilities are more specific than `rounded-2xl`, so they win
 * whatever order the class list ends up in.
 */
const CORNERS: Record<CrewmateRunPosition, string> = {
  single: 'rounded-2xl',
  start: 'rounded-2xl rounded-bl-md',
  cont: 'rounded-2xl rounded-l-md',
  end: 'rounded-2xl rounded-tl-md',
}

/** Surface + padding + width, every bubble alike. A FILLED neutral gray, no
 *  border: the iMessage pairing #17839 chose — the user's own bubble on the
 *  right is the filled accent one, the crewmate's on the left the gray one, so
 *  colour tells the two speakers apart before alignment does. The fill and its
 *  token scope live under `.crewmate-bubble` in index.css: the fill is the
 *  theme's `--bg-hover` (`--bg-elevated` and `--card` equal the page background
 *  in kiro-light, highcontrast-light and everforest-light — contrast 1.00, the
 *  bubble vanishes — while `--bg-hover` sits at least 1.09 above the page in
 *  every shipped theme, the same step iMessage's gray takes), and inside the
 *  bubble the surface tokens its contents paint with (`--bg-hover` for the
 *  kiro-light code patch and every `hover:bg-bg-hover` control, `--bg-elevated`,
 *  `--card`) are moved one step off that fill, or a patch painted in the fill's
 *  own colour would disappear. Text is the page's own `--text`, which every
 *  theme already keeps readable on `--bg-hover`. In forced-colors mode the fill
 *  is taken away, so a border is drawn there and only there. The markdown's
 *  outermost first/last block margins are zeroed so the bubble's own padding is
 *  the whole inset. The width follows the user's bubble: `w-fit max-w-full`, so
 *  a short reply hugs its text and a long one, a wide table or a long code
 *  block grows to the content column the transcript row clamps to
 *  --mc-content-width and wraps or scrolls there, and Settings → Chat →
 *  Content Width caps it as it caps the user's bubble. Some blocks size
 *  themselves to the box around them and have no width of their own to fit
 *  to: a `<mcwidget>` frame and its streaming placeholder, a mermaid diagram
 *  (drawn `width="100%"`) and its streaming placeholder, an outermost raw
 *  `<svg>` with a percentage width, or with a viewBox, no width and no height
 *  or a percentage one (marked by `rehypeMarkSvgWithoutWidth`, which first
 *  removes any `data-fills-bubble` the message's own HTML carries; a nested
 *  `<svg>` and KaTeX's own are never marked), and the `[GRILL:]` card, whose
 *  fields grow with what is typed. Inside `w-fit` they collapse or widen as
 *  they fill, so each carries `data-fills-bubble` and a bubble that holds one
 *  spans the column (`has-[[data-fills-bubble]]:w-full`). The markdown widget
 *  carries it too: every widget streams in as the placeholder, so without it
 *  a markdown widget's bubble would shrink when the widget completes. So do
 *  an excalidraw diagram, its failure box and its streaming placeholder: the
 *  block is empty until its lazy renderer draws the scene, so without it the
 *  bubble would collapse to a sliver, then jump to the diagram. So do a
 *  PlantUML block, whose source gives way to the picture when the host's
 *  render answers, and a link preview card with the paragraph it replaces
 *  while the preview loads: without the mark the bubble would jump from the
 *  source or the address to the picture or the card. So does a
 *  warm brief's waiting cards block: inside `w-fit` its row of cards shrinks
 *  toward the cards' 140px bases, so a short ask wraps that fits on one line
 *  across the column. A finished brief has no waiting cards and fits its
 *  text. A view the reader switches (the raw markdown, a card's Raw view) or
 *  a card they open in place may change the width, as content that needs more
 *  room does. A change card is its own row, never inside a bubble, and spans
 *  the column on its own. No `ch` cap: it would stop every reply short of the
 *  column whatever the setting says. */
const BUBBLE_BASE =
  'crewmate-bubble forced-colors:border px-3.5 py-1.5 w-fit max-w-full has-[[data-fills-bubble]]:w-full [&>.group>:first-child]:mt-0 [&>.group>:last-child]:mb-0'

/** Classes for the crewmate's message bubble at `pos`. */
export function crewmateBubbleClass(pos: CrewmateRunPosition): string {
  return `${BUBBLE_BASE} ${CORNERS[pos]}`
}

/** The run's corner rule alone, for a surface in the run that draws its own
 *  box (a change card or guide offer). */
export function crewmateCornerClass(pos: CrewmateRunPosition): string {
  return CORNERS[pos]
}

/** Vertical rhythm of a row. Bubbles inside a run sit close but never touch:
 *  6px between two bordered surfaces reads as one speaker pausing, 2px read as
 *  one bubble with a seam. A run opens with twice that, which is all that
 *  separates two turns now that no author line does. */
export function crewmateRowClass(pos: CrewmateRunPosition): string {
  return opensCrewmateRun(pos) ? 'mt-3' : 'mt-1.5'
}
