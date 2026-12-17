import type { ChatMessage } from '../../types'
import { isSystemNoticeKind } from '../../lib/systemNotice'
import { isStopEvent } from '../../lib/stopEvent'
import { isRetryNotice } from '../../lib/retryNotice'
import { isNoteRow } from '../../lib/noteContract'
import { isHiddenInvisibleAssistantRow } from '../../utils/invisibleText'
import { findLastOptionMarker, stripMarkersForDisplay, optionsOf } from './optionMarker'
import { extractInlineThinking } from './inlineThinking'
import { hasGrillCard } from './grillMarker'
import { optionActionsOf, type OfferedActions } from './optionActionTag'

/** A message split into the prose the user reads and the choices offered alongside it. */
export interface ParsedOptions {
  /** `content` with every marker removed, trimmed — what a transcript should render. */
  text: string
  /** Choices from the LAST marker, in the order the agent listed them. */
  options: string[]
  /** `[OPTIONS:]` allows several picks; `[OPTION:]` is a single choice. */
  multi: boolean
}

export function parseOptions(content: string): ParsedOptions {
  // `findLastOptionMarker` applies BOTH halves of the grammar: the pattern that finds
  // candidates, and the check that a candidate's terminating closer is its own rather
  // than an unmatched opener's partner. The pattern is module-private precisely so
  // this cannot be done by halves. It also clones the regex per call, so the g-flag
  // `lastIndex` hazard is no longer a caller's problem to remember.
  const last = findLastOptionMarker(content)
  if (!last || last.index === undefined) return { text: content, options: [], multi: true }
  // The marker pattern is a two-branch alternation (line-anchored-with-wrappers
  // vs mid-line): groups 1/2 belong to the first branch, 3/4 to the second, and
  // exactly one pair is defined per match. `??` (not `||`) so an empty label
  // string from the matched branch is kept rather than falling through.
  const multi = !!(last[1] ?? last[3]) // [OPTIONS:] is the multi-select syntax; [OPTION:] is single
  // `optionsOf`, not a local split: `stripMarkersForDisplay` asks the SAME question to
  // decide whether this marker renders anything, and two copies of the split are how a
  // marker that offers nothing was treated as its own renderer.
  const options = optionsOf(last)
  // Strip ALL accepted markers from the displayed text (not just the last) so a stray
  // earlier marker can't leak as raw "[OPTION: …]" syntax to the user; options still
  // come from the LAST marker. A REFUSED candidate is deliberately left in place — it is
  // prose the user should still see, and removing it is the defect the check exists to
  // prevent. `searchableText` uses the same helper so screen and search agree.
  const text = stripMarkersForDisplay(content).trim()
  return { text, options, multi }
}

export interface FollowUpDerivation {
  /** Read-only: every "no options" result shares one frozen array (see `NO_FOLLOW_UPS`). */
  followUpOptions: readonly string[]
  /**
   * Identity of the row the options were derived from — `meta.mid` when
   * present, else the row's `ts`, else an index fallback. `null` when no
   * options are on offer (streaming, question pending, user boundary, none).
   *
   * Consumers that must know whether the CHIPS THEMSELVES changed — not just
   * their labels — compare this instead of the option labels: two consecutive
   * turns can end on byte-identical footers, so a label key cannot tell a
   * fresh offer from a stale one after a single-write transcript hydration.
   */
  followUpSourceKey: string | null
  /**
   * The marker's select mode: `true` for `[OPTIONS:]` (several picks compose),
   * `false` for `[OPTION:]` (a pick replaces the previous one). `true` when no
   * options are on offer, so a caller that ignores it keeps multi-select.
   */
  followUpMulti: boolean
  /** The labels the same row's `note=` control tags offer, in reading order. */
  followUpNotes: readonly string[]
}

/** The one "no options on offer" array. A fresh `[]` per derivation changes
 *  identity on every streamed chunk and re-renders every memoized consumer of
 *  `followUpOptions`, so every empty result returns this same frozen array. */
const NO_FOLLOW_UPS: readonly string[] = Object.freeze([])
const NO_NOTES: readonly string[] = Object.freeze([])
const NO_ACTIONS: OfferedActions = Object.freeze({ notes: NO_NOTES })
const NONE: FollowUpDerivation = Object.freeze({ followUpOptions: NO_FOLLOW_UPS, followUpSourceKey: null, followUpMulti: true, followUpNotes: NO_NOTES })

/**
 * Identity of the transcript row *m* sits at index *i* of, stable across
 * pagination AND across a hydration that enriches the row.
 *
 * The order matters and is NOT arbitrary: `meta.clientTs` is checked FIRST
 * because it is the only component guaranteed stable for the whole life of a
 * row. The store stamps it on any row lacking a server `ts` and then
 * deliberately CARRIES it onto the reloaded server copy (see
 * `transcript.ts` in `store/chat` — "the renderer keys virtual rows by
 * `clientTs ?? ts`, so without this the row's key flips bornKey -> serverTs"),
 * so this helper matches the store's own keying convention rather than
 * inventing a second, conflicting one.
 *
 * Checking `mid` first would break that: a reconnect refresh preserves
 * `clientTs` but ADDS a server `mid`, so the same row would re-key mid-flight and
 * a byte-identical footer would read as a fresh offer. `mid` and `ts` remain as fallbacks for rows that never carried a
 * client stamp; the index fallback is a last resort for fixture-grade rows, and
 * a history prepend cannot re-key a real row.
 */
const rowIdentity = (m: ChatMessage, i: number): string =>
  (m.meta?.clientTs as string | undefined)
  ?? (m.meta?.mid as string | undefined)
  ?? m.ts
  ?? `idx:${i}`

/**
 * Derive the follow-up `[OPTIONS:]` buttons for the current chat by scanning
 * backward for the most recent real assistant turn.
 *
 * Three messages short-circuit the scan:
 *  - a `user` message ends the previous turn, so its options no longer apply →
 *    return none. UNLESS that turn ended unanswered: see `unanswered` below.
 *  - a `queued` message means the user already acted (Quick Send while the
 *    slot was busy). The optimistic user bubble was suppressed, but the intent
 *    is identical — hide options immediately so they don't linger until the
 *    queue drains. This stop is UNCONDITIONAL: no unanswered-turn exception.
 *  - a `compaction` notice is skipped. Auto-compaction appends a
 *    "✅ Conversation compacted" message with the `assistant` role but tagged
 *    `kind="compaction"` (see `chat_utils._broadcast_compaction_result`). It
 *    carries no `[OPTIONS:]` marker, so without this skip it would shadow the
 *    real options-bearing turn it follows and the buttons would vanish after a
 *    compaction. The marker rides in `meta.kind` on both the live websocket
 *    frame and the history reload; a top-level `kind` is still honoured.
 *
 * A `user`/`queued` row is only a valid stop because it means "the user has
 * answered, so the question is closed". A `user` row whose turn FAILED or was
 * STOPPED answered nothing — the question is still open and the choices still
 * apply — but the row stays in the feed forever, so an unconditional stop hid
 * the pills permanently and the user had to retype the choice by hand.
 * `unanswered` tracks a terminal error row or a `stop_event` card seen while
 * scanning backward and lets exactly ONE such row be crossed, re-armed per
 * error or Stop so repeated failed or stopped attempts each get crossed.
 * Picking again after a Stop is safe: the next turn carries
 * `cancelled_turn_preamble`, which tells the agent the earlier attempt was
 * cancelled. A `queued` row is NEVER crossed: unlike a `user` row it leaves a
 * live entry in `slot._queue`, which only a hard kill clears, so the choice
 * still runs when the queue drains — re-offering the pill would run it a
 * second time.
 * `error` is the role to key on, but NOT on its own: the backend reaches the feed
 * with role `error` for a terminal failure AND for an auto-retry notice whose
 * recovery is already queued, so only a row without `TRANSIENT_RETRY_KIND` may
 * license a crossing — otherwise the pill re-runs a choice already re-running.
 * A failed turn can also flush the text it streamed as a real assistant row
 * before the error card, so an option-less assistant row under a live
 * `unanswered` from an ERROR is crossed too — otherwise a partial answer
 * shadows the question that is still open. The trade is deliberate: nothing on
 * the row marks it partial rather than complete, so an error arriving after a
 * genuinely finished option-less reply reads the same way and can re-offer the
 * previous turn's choices.
 * A Stop licenses crossing the `user` row only, never an option-less assistant
 * row: chips are read from the newest assistant reply alone
 * (docs/decisions/2026-09-13-options-are-read-from-the-newest-reply-only.md),
 * so a stopped turn re-offers them only when it saved no reply text, and offers
 * nothing when its partial reply, before or after the Stop card, is the newest.
 *
 * `questionPending` suppresses the pills while an `ask_question` card is on
 * screen for the same slot, so the user is never offered the same choice twice
 * in two different widgets. The card wins because it is the one holding the
 * agent: it blocks a tool call, whereas the pills only compose a next message.
 * Clicking a pill against a blocked turn queues text that turn can never
 * consume, leaving the user waiting on an answer the agent never receives.
 * Callers that never render a card pass nothing — suppressing pills there would
 * leave that surface with no way to answer at all.
 *
 * `movedOnRow` hides the pills once a running turn has moved past the row that
 * offered them: a row it matches that is newer than the offering row means the
 * agent kept working, so the question is stale (#15926). While the offering row
 * is still the newest one, the pills stay, so a pick can be steered into the
 * turn. The caller passes it only while its turn runs, and defines which rows
 * count, because this module renders nothing and so cannot import the display
 * layer's row classifiers. Callers that hide pills for the whole busy turn pass
 * nothing.
 */
export function deriveFollowUpOptions(
  messages: ChatMessage[],
  isStreaming: boolean,
  questionPending = false,
  movedOnRow?: (m: ChatMessage) => boolean,
): FollowUpDerivation {
  if (isStreaming || questionPending) return NONE
  // The newest turn ended in a terminal error or a Stop, so the user row that began
  // it answered nothing and may be crossed once.
  let unanswered = false
  // The licence came from a Stop, which may cross the user row but no assistant row.
  let stopped = false
  // A row newer than the offering row that shows the running turn moved on.
  let movedOn = false
  // A crossed user turn is still owed an answer, so no action from before it is offered.
  let crossedUser = false
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    // Not a row at all: skipped, as the gateway skips it.
    if (!m || typeof m !== 'object') continue
    if (movedOnRow?.(m)) { movedOn = true; continue }
    // A Stop leaves the question open: the stopped turn answered nothing, and the next
    // turn carries `cancelled_turn_preamble`, so picking again does not run the choice twice.
    // Its licence crosses the user row only: chips come from the newest assistant reply
    // (docs/decisions/2026-09-13-options-are-read-from-the-newest-reply-only.md).
    if (isStopEvent(m)) { unanswered = true; stopped = true; continue }
    // Only a TERMINAL error licenses a crossing. A retry notice means the recovery is
    // already queued, so re-offering the pill would run the same choice a second time.
    if (m.role === 'error') { if (!isRetryNotice(m)) unanswered = true; continue }
    // `queued` is an UNCONDITIONAL stop: its queue entry OUTLIVES the error or Stop (only
    // a hard kill clears the queue), so re-offering the pill would run the choice a second time.
    if (m.role === 'queued') return NONE
    if (m.role === 'user') {
      if (!unanswered) return NONE
      // Cross this unanswered turn and keep looking. Re-armed only by another error or
      // Stop, so a SUCCESSFUL turn further back still stops the scan.
      unanswered = false
      stopped = false
      crossedUser = true
      continue
    }
    if (isSystemNoticeKind(m.kind ?? (m.meta?.kind as string | undefined))) continue
    // A say-nothing reply (a quiet patrol cycle's bare U+200B) is not drawn, so the
    // question above it is still the newest thing the user reads: its chips stay.
    // Same rule the transcript and the assistant footer use to skip that row. A
    // reply that is only a steering note asks nothing either; a steer the user
    // sent left a user row, which ends this scan before it gets here.
    if (isHiddenInvisibleAssistantRow(m, { steerChip: false })) continue
    // A note may carry options, so a zero-token cron can offer an action without an LLM turn.
    // `isNoteRow` also matches a rehydrated note, whose class the history format drops.
    // A note a `note=` chip wrote is the person's answer to the offer above it, as a sent
    // reply is: nothing above it is on offer any more.
    if (m.role === 'inject' && isNoteRow(m) && m.meta?.optionAction === 'note') return NONE
    // A row is data an app may hand in as it read it: a `content` that is not a string
    // offers nothing, as the gateway reads it, and must not throw.
    if (m.role === 'inject' && isNoteRow(m) && typeof m.content === 'string' && m.content) {
      const parsed = parseOptions(m.content)
      if (parsed.options.length) {
        if (movedOn) return NONE
        // A note row still gets an identity: the bar keys its render off it, and a note whose
        // options never re-key would let a later identical note reuse the earlier row's key.
        return { followUpOptions: parsed.options, followUpSourceKey: rowIdentity(m, i), followUpMulti: parsed.multi, followUpNotes: NO_NOTES }
      }
      continue
    }
    if (m.role === 'assistant' && typeof m.content === 'string' && m.content) {
      // A marker inside an inline `<thinking>` block is the model planning
      // its reply, not an offer: the bubble hides that block, so its choices
      // must not surface as chips either.
      const cleaned = extractInlineThinking(m.content).cleaned
      // A reply with a `[GRILL:]` discussion card offers its choice on the card:
      // its own chips would offer the same turn twice, and it is a finished
      // offer, so no error may reach back past it to an older turn's chips.
      if (hasGrillCard(cleaned)) return NONE
      const { options, multi } = parseOptions(cleaned)
      // A row the unanswered turn flushed is under a live `unanswered`: that turn ended in
      // an error or a Stop, so its option-action tags are no offer.
      const actions = crossedUser || unanswered ? NO_ACTIONS : optionActionsOf(cleaned)
      const offers = options.length > 0 || actions.notes.length > 0
      // A failed turn can flush the text it streamed as a real assistant row before the
      // error card, and that option-less row shadowed the question exactly as the `user`
      // row did. Crossing does NOT consume the licence: the `user` row below still needs
      // it. A Stop's licence does not cross it: that row is the newest reply, and it offers nothing.
      if (!offers && unanswered && !stopped) continue
      if (!offers || movedOn) return NONE
      return { followUpOptions: options.length ? options : NO_FOLLOW_UPS, followUpSourceKey: rowIdentity(m, i), followUpMulti: multi, followUpNotes: actions.notes }
    }
  }
  return NONE
}
