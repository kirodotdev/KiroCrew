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
 * Whatever the setting, `thoughtLine` masks credential values before the cut,
 * and leaves out a run of text that may be a credential still arriving.
 */
import type { ChatMessage } from '../../types'
import { isStopEvent } from '../../lib/stopEvent'
import { opensRunTurn } from '../../pages/chat/groupDisplayItems'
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
 *  reply. Steers, approvals and the open text row are read past.
 *
 *  shortcut: a row written below the live burst while the turn runs ends the
 *  scan too: a steer turns the open text row into a reply row, and a failed
 *  send writes an error card. The line then has no reasoning text until a
 *  burst opens below that row. Anchor the scan at the running turn's start if
 *  that is reported. */
export function currentThinking(messages: readonly ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'thinking') return m.content || ''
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

const SPACE = /\s/u

/** A plain word: letters with nothing between them and no capital after the
 *  first, with brackets, quotes or sentence marks at either end. Letters with
 *  no case (CJK, Thai), modifier letters and combining marks count as
 *  lowercase, so a language written without spaces still streams. The ends
 *  take no '#', '%', '&', '*', '/', '@' or '\', which URLs, paths and tokens
 *  use, so a run with '://' after its letters is never plain. A dash, an
 *  underscore or a symbol such as '|' or '=' is never part of one. */
const PLAIN_WORD = /^(?:(?![#%&*/@\\])[\p{Ps}\p{Pi}\p{Po}])*\p{L}\p{M}*(?:[\p{Ll}\p{Lo}\p{Lm}]\p{M}*)*(?:(?![#%&*/@\\])[\p{Pe}\p{Pf}\p{Po}])*$/u

/** *line*, the masked newest paragraph, without the run of non-space
 *  characters it ends in, unless that run is a plain word (`PLAIN_WORD`).
 *  While a trace streams, that run can be the start of a credential the mask
 *  cannot recognise yet: a URL before its `@`, a key before its last
 *  character. The mask has read the run first, so a run that completes a
 *  credential (an `@`, the `KEY` of a key header) has masked all of it, and a
 *  `[REDACTED]` the line ends in is left out like any other run until a space
 *  follows. Every credential the mask knows has a digit, a symbol, a
 *  punctuation mark or a capital after the first letter ahead of its secret
 *  (`AKIA`, `xoxb-`, `eyJ`, `https://`), and so does its base64 encoding, so a
 *  plain word is at most a head such as "xoxb", "ey" or "https:". A key
 *  assignment's value can be a plain word, but the mask hides it from its
 *  first character, since it reads the value with its name (`maskedParts`).
 *
 *  shortcut: a run in a script written without spaces that has a capital, a
 *  digit or a punctuation mark between its letters (a Chinese sentence with
 *  "AWS" or "，" inside it) is left out whole until a space or line break
 *  follows it. Split the run at script boundaries and at that script's own
 *  punctuation if that is reported. */
function withoutUnfinishedRun(line: string): string {
  let start = line.length
  while (start > 0 && !SPACE.test(line[start - 1])) start--
  return PLAIN_WORD.test(line.slice(start)) ? line : line.slice(0, start)
}

/** The bodies of *last* and of at most *count* - 1 paragraphs of *text*
 *  before it, in order. */
function bodiesThrough(text: string, last: { start: number; body: string }, count: number): string[] {
  const bodies = [last.body]
  for (let end = last.start; bodies.length < count && end > 0; ) {
    const before = paragraphBefore(text, end)
    if (!before.body) break
    bodies.push(before.body)
    end = before.start
  }
  return bodies.reverse()
}

/** *text* through its *newest* paragraph with credential values masked, split
 *  into its paragraphs, oldest first. Both paragraphs the line can show are
 *  cut from this one mask, which reads the newest paragraph with the three
 *  before it, so the paragraph before the newest has its own two. A key
 *  assignment's pattern spans blank lines, so its name, its ':' or '=' and its
 *  value can sit in three paragraphs in a row, and a value that opens a
 *  paragraph is masked only when the mask sees the name. A span can also end
 *  in the newest paragraph, as a URL's user-info does at its '@', and then it
 *  stays masked in the paragraph before too. No paragraph body holds a blank
 *  line and no placeholder the mask writes holds a line break, so the blank
 *  lines in the masked text are exactly the joins no masked span swallowed,
 *  and counting them is exact. When a span swallowed one, a part starts in an
 *  earlier paragraph, whose own key name can sit outside the four, so the
 *  whole trace through the newest paragraph is masked instead, joined the same
 *  way. A part that starts at an earlier join shows nothing unmasked either.
 *  The caller masks the part it shows once more on its own, because the
 *  base64 check masks the first copy of a chunk's text, which can sit inside a
 *  longer run in a paragraph before, and would then leave the shown copy as
 *  written. */
function maskedParts(text: string, newest: { start: number; body: string }): string[] {
  const near = bodiesThrough(text, newest, 4)
  let masked = sanitizeLlmOutput(near.join('\n\n'))
  if (masked.split('\n\n').length < near.length) {
    masked = sanitizeLlmOutput(bodiesThrough(text, newest, Infinity).join('\n\n'))
  }
  return masked.split('\n\n')
}

/** One line for a reasoning trace: its newest paragraph (each paragraph of a
 *  summarised trace is one step of the model's thinking), with credential
 *  values masked, whitespace collapsed and clamped. '' for an empty trace.
 *
 *  The mask is the one the status line gives a tool's purpose
 *  (`sanitizeLlmOutput`), whatever the redaction setting is. It reads the
 *  newest paragraph with the three before it (`maskedParts`), so a key named
 *  in one paragraph masks a value that opens the next, and the fallback to the
 *  paragraph before is cut from the same masked text, so a span the newest
 *  paragraph completes stays masked in it. It runs before the clamp, so a cut
 *  can never leave part of a credential the mask no longer recognises. While
 *  the trace does not end in a space or line break, its newest paragraph is
 *  still streaming: after the mask, the run it ends in is left out unless it
 *  is a plain word (`withoutUnfinishedRun`). When what is left is short, the
 *  line falls back to the paragraph before, which is complete and never cut.
 *  So neither the line nor the caption's tooltip, which shows it whole, holds
 *  that run. A URL stays as written, as plain text: nothing here is a link. */
export function thoughtLine(text: string): string {
  const parts = maskedParts(text, paragraphBefore(text, text.length))
  let line = sanitizeLlmOutput(parts[parts.length - 1])
  if (!SPACE.test(text.slice(-1))) line = withoutUnfinishedRun(line)
  if (line.trim().length < MIN_PARAGRAPH_CHARS && parts.length > 1) {
    line = sanitizeLlmOutput(parts[parts.length - 2])
  }
  return clampActivityText(line, THOUGHT_MAX_CHARS)
}
