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
 * Whatever the setting, `thoughtLine` masks credential values with the shared
 * mask (`sanitizeLlmOutput`) before the cut. It adds no masker of its own: the
 * main chat's `ThinkingBlock` draws the same rows unmasked to the same reader,
 * and any other reader gets them through `for_socket`.
 */
import type { ChatMessage } from '../../types'
import { isStopEvent } from '../../lib/stopEvent'
import { noticeKindOf } from '../../lib/systemNotice'
import { isEnvelopeRow, opensRunTurn } from '../../pages/chat/groupDisplayItems'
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
 *  what comes next, so the scan stops at the call. It also stops at the
 *  turn's opening row, and where the turn before it ended: at its reply, an
 *  error card or a stop card (`isStopEvent`). A parked send's turn has only
 *  that end to stop at, since its row was written above the turn before it,
 *  and a turn that errors, or is stopped before it replies, writes no stamped
 *  reply. Steers, approvals, queued cards and the open text row are read past,
 *  and so are the assistant-role rows another writer appends while the turn
 *  runs: an envelope (`isEnvelopeRow`: a workflow result or a sub-agent
 *  completion) and a Task Runner notice in the chat that started the run
 *  (`taskrunner_notice`). A compaction, session-reload or session-switch
 *  notice still ends the scan.
 *
 *  shortcut: a row written below the live burst while the turn runs ends the
 *  scan too: a steer turns the open text row into a reply row, and a failed
 *  send writes an error card. The line then has no reasoning text until a
 *  burst opens below that row. Anchor the scan at the running turn's start if
 *  that is reported.
 *
 *  shortcut: the next chunk opens a new `thinking` row below an envelope or a
 *  Task Runner notice, since the store does not read either as out of band
 *  (`isOutOfBandRow` in `store/chat/thinking.ts`), so the line restarts at
 *  that burst's first words. Extend the open burst past them if that is
 *  reported. */
export function currentThinking(messages: readonly ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'thinking') return m.content || ''
    if (isEnvelopeRow(m) || (m.role === 'assistant' && noticeKindOf(m) === 'taskrunner_notice')) continue
    if (m.role === 'tool' || m.role === 'assistant' || m.role === 'error' || isStopEvent(m) || opensRunTurn(m)) return ''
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
 *  summarised trace is one step of the model's thinking), or the paragraph
 *  before it while the newest is shorter than `MIN_PARAGRAPH_CHARS`, with
 *  credential values masked, whitespace collapsed and clamped. '' for an empty
 *  trace.
 *
 *  The mask is the one the status line gives a tool's purpose
 *  (`sanitizeLlmOutput`), whatever the redaction setting is. It runs on the
 *  shown paragraph before the clamp, so a cut can never leave part of a
 *  credential the mask no longer recognises. A URL stays as written, as plain
 *  text: nothing here is a link. */
export function thoughtLine(text: string): string {
  const newest = paragraphBefore(text, text.length)
  let shown = newest.body
  if (shown.trim().length < MIN_PARAGRAPH_CHARS && newest.start > 0) {
    shown = paragraphBefore(text, newest.start).body || shown
  }
  return clampActivityText(sanitizeLlmOutput(shown), THOUGHT_MAX_CHARS)
}
