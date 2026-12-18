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
 * Whatever the setting, `thoughtLine` first masks every private-key block,
 * from its BEGIN line to its END line or to the end of the trace while END has
 * not arrived, then masks credential values over the whole trace, both before
 * any cut, and leaves out a run of text that may be a credential still
 * arriving.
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

/** A mark of a script written without spaces: CJK symbols and punctuation
 *  (U+3000 to U+303F), the katakana middle dot, and fullwidth and halfwidth
 *  punctuation. No pattern of the shared mask uses one. */
const NO_SPACE_MARK = /[\u3000-\u303F\u30FB\uFF01-\uFF0F\uFF1A-\uFF20\uFF3B-\uFF40\uFF5B-\uFF65]/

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
 *  first character, since it reads the whole trace, the value with its name
 *  (`thoughtLine`). A private-key body never reaches here: its block is masked
 *  from the moment its label is whole (`PRIVATE_KEY_BLOCK`).
 *
 *  A script written without spaces runs a whole sentence together, so a mark
 *  of its own (`NO_SPACE_MARK`, such as '、' or '。') also ends the run, and
 *  only the text after the last one is left out. Of the credentials the mask
 *  recognises only once they are whole, just a URL's user-info can hold such
 *  a mark, so the run keeps its start when the text before its last mark
 *  holds a '://'.
 *
 *  shortcut: a run in a script written without spaces that has an ASCII ','
 *  or '.', or a capital or a digit between its letters (a Chinese sentence
 *  with "AWS" inside it), is left out from its last mark until a space or line
 *  break follows it. Split the run at script boundaries if that is reported. */
function withoutUnfinishedRun(line: string): string {
  let start = line.length
  while (start > 0 && !SPACE.test(line[start - 1])) start--
  let mark = line.length
  while (mark > start && !NO_SPACE_MARK.test(line[mark - 1])) mark--
  if (mark > start && !line.slice(start, mark).includes('://')) start = mark
  return PLAIN_WORD.test(line.slice(start)) ? line : line.slice(0, start)
}

/** A private-key block: a BEGIN line whose label ends in PRIVATE KEY or
 *  PRIVATE KEY BLOCK (RSA, DSA, EC, OPENSSH, PKCS#8, ENCRYPTED, SSH2, PGP),
 *  through the END line with the same label, or through the end of the text
 *  while that END has not arrived. The shared mask hides only an RSA, DSA, EC
 *  or OPENSSH header line, never the key under it. This matches once the label
 *  is whole, before its closing dashes, and a key body only follows a whole
 *  label, so no streamed state shows one. A blank line inside the block, after
 *  the Proc-Type and DEK-Info headers of a legacy encrypted key, is masked
 *  with it. The dashes are optional, for a block with four, none, or a space
 *  before BEGIN (SSH2), and any one whitespace character may part the words,
 *  as the shared mask allows. Its placeholder holds no line break, space, ':'
 *  or '@', so it cannot make a blank line or give a URL's user-info its ':' or
 *  '@'.
 *
 *  shortcut: a label named in prose with no END masks the rest of the burst.
 *  End the block where its key body stops if that is reported. */
const PRIVATE_KEY_BLOCK = /-{0,5}BEGIN\s((?:[A-Z0-9]+\s){0,3}PRIVATE\sKEY(?:\sBLOCK)?)[\s\S]*?(?:END\s\1-*|$)/g

/** *part* masked until a pass changes nothing. One pass is not enough: the
 *  base64 check masks the first copy of a chunk's text, and a copy inside a
 *  longer run before the shown one takes that pass. The loop ends, since a
 *  pass that changes the part turns text outside the placeholders into one. */
function maskedPart(part: string): string {
  for (let next = sanitizeLlmOutput(part); next !== part; next = sanitizeLlmOutput(part)) part = next
  return part
}

/** One line for a reasoning trace: its newest paragraph (each paragraph of a
 *  summarised trace is one step of the model's thinking), with credential
 *  values masked, whitespace collapsed and clamped. '' for an empty trace.
 *
 *  One mask reads the whole trace before any cut: first every private-key
 *  block is masked (`PRIVATE_KEY_BLOCK`), then the mask the status line gives
 *  a tool's purpose runs (`sanitizeLlmOutput`), whatever the redaction
 *  setting is. The shown paragraph and its fallback are both cut from that
 *  one result, so a span that crosses a blank line (a key named in one
 *  paragraph and its value in the next, a URL's user-info that a later '@'
 *  completes) stays masked in each, and the clamp can never leave part of a
 *  credential the mask no longer recognises. Each shown part is masked once
 *  more on its own (`maskedPart`). While the trace does not end in a space or
 *  line break, its newest paragraph is still streaming: after the mask, the
 *  run it ends in, or the part of it after its last mark of a script written
 *  without spaces, is left out unless it is a plain word
 *  (`withoutUnfinishedRun`). When what is left is short, the line falls back
 *  to the paragraph before, which is complete and never cut. So neither the
 *  line nor the caption's tooltip, which shows it whole, holds that run. A URL
 *  stays as written, as plain text: nothing here is a link.
 *
 *  shortcut: the mask reads the whole burst on every render, about 0.08 ms per
 *  KB. Bound it to a tail, tested against this whole-trace mask as the
 *  reference, if a long burst is reported slow.
 *
 *  shortcut: a masked span that swallows blank lines merges paragraphs, so the
 *  line can start in an earlier one. This is the URL over-match: an early URL
 *  with a ':' and a later '@'. Start the line after the span if that is
 *  reported. */
export function thoughtLine(text: string): string {
  const masked = sanitizeLlmOutput(text.replace(PRIVATE_KEY_BLOCK, '[REDACTED]'))
  const newest = paragraphBefore(masked, masked.length)
  let line = maskedPart(newest.body)
  if (!SPACE.test(text.slice(-1))) line = withoutUnfinishedRun(line)
  if (line.trim().length < MIN_PARAGRAPH_CHARS && newest.start > 0) {
    const before = paragraphBefore(masked, newest.start).body
    if (before) line = maskedPart(before)
  }
  return clampActivityText(line, THOUGHT_MAX_CHARS)
}
