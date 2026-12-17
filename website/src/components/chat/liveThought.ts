/**
 * liveThought — what a crewmate is thinking about right now, as one line for
 * the chat's status caption (`CrewmateLiveActivity`).
 *
 * The reasoning already reaches the tab: the harness streams it
 * (`agent_thought_chunk`), the gateway relays it as `chat_thinking`, and the
 * store keeps it as a live `thinking` row per burst (`sseThinkingChunk`). The
 * crewmate chat never draws those rows (`filterCrewmateChat`), so without this
 * the caption could only say "Thinking…" for the whole burst, which on a Bot
 * is the longest phase of a turn.
 *
 * What redacts the reasoning on its way to the tab depends on the owner's
 * credential-redaction setting, which is off by default
 * (`DEFAULT_REDACTION_ENABLED` in `security/redaction_switch.py`). With the
 * setting on, the turn's own stream redactor (`_thinkred` beside `_wsred` in
 * `dashboard/chat_turn/turn_entry.py`) redacts every reasoning frame for every
 * reader. With it off, that redactor stands down inside the chat turn's output
 * seam (`output_seam(CHAT)` in `dashboard/chat_runner.py`), so the owner's tab
 * gets the reasoning as written. A reader who is not the owner gets each
 * `chat_thinking` slice through the per-socket streaming redactor in
 * `dashboard/redaction_audience.py` (`for_socket`, `_streamed_frame`), which
 * runs only while the setting is off. Once the setting is on, a stream that
 * began while it was off stays on that redactor until the slot's `chat_done`.
 * Whatever the setting, `thoughtLine` masks credential values before the cut.
 */
import type { ChatMessage } from '../../types'
import { isTurnEnd, opensRunTurn } from '../../pages/chat/groupDisplayItems'
import { clampActivityText } from '../../pages/members/pillActivity'
import { sanitizeLlmOutput } from '../../utils/sanitize'

/** Longest thought line, in code points. The caption truncates by CSS; this
 *  only keeps a long trace from putting kilobytes of text in the DOM. */
export const THOUGHT_MAX_CHARS = 200

/** A newest paragraph shorter than this is still being written, so the line
 *  keeps the paragraph before it rather than flash its first word or two. */
const MIN_PARAGRAPH_CHARS = 40

/** The running turn's reasoning since its last tool call: the newest
 *  `thinking` row, or '' when the turn has not reasoned since that call. A
 *  burst from before the call is about the step that call took, not about
 *  what comes next, so the scan stops at the call. It also stops where the
 *  turn began: at its opening row, or at the stamped reply of the turn before
 *  it (`isTurnEnd`), which is the only boundary a parked send's turn has, since
 *  its row was written above that turn's rows. */
export function currentThinking(messages: readonly ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'thinking') return m.content || ''
    if (m.role === 'tool' || opensRunTurn(m) || isTurnEnd(m)) return ''
  }
  return ''
}

/** The paragraph of *text* that ends at *end* (exclusive), and where it starts. */
function paragraphBefore(text: string, end: number): { start: number; body: string } {
  const head = text.slice(0, end).trimEnd()
  const cut = head.lastIndexOf('\n\n')
  return cut < 0 ? { start: 0, body: head } : { start: cut, body: head.slice(cut + 2) }
}

/** One line for a reasoning trace: its newest paragraph (each paragraph of a
 *  summarised trace is one step of the model's thinking), with credential
 *  values masked, whitespace collapsed and clamped. '' for an empty trace.
 *
 *  The mask is the one the status line gives a tool's purpose
 *  (`sanitizeLlmOutput`), whatever the redaction setting is. It runs before the
 *  clamp, so a cut can never leave part of a credential the mask no longer
 *  recognises. A URL stays as written, as plain text: nothing here is a link. */
export function thoughtLine(text: string): string {
  const last = paragraphBefore(text, text.length)
  let body = last.body
  if (body.trim().length < MIN_PARAGRAPH_CHARS && last.start > 0) {
    body = paragraphBefore(text, last.start).body || body
  }
  return clampActivityText(sanitizeLlmOutput(body), THOUGHT_MAX_CHARS)
}
