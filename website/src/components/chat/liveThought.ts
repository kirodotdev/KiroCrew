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
 * not arrived (a BEGIN label with its dashes, or one with none that a body,
 * a header line, closing dashes or a line break follows), then masks
 * credential values over the whole trace, both before any cut, and leaves out
 * a run of text that may be a credential still arriving.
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
 *  from the moment its label is whole (`withoutKeyBlocks`).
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

/** A private-key label: BEGIN, up to three words, then PRIVATE KEY or PRIVATE
 *  KEY BLOCK (RSA, DSA, EC, OPENSSH, PKCS#8, ENCRYPTED, SSH2, PGP), with the one
 *  to five dashes before it when it has them, and an optional space after those
 *  dashes (SSH2). Any one whitespace character may part its words, as the
 *  shared mask allows. */
const KEY_LABEL = /(-{1,5} ?)?BEGIN\s((?:[A-Z0-9]+\s){0,3}PRIVATE\sKEY(?:\sBLOCK)?)/g

/** The end of a text that a label with its dashes is still arriving in: the
 *  dashes and the start of BEGIN and the words after it, short of a whole
 *  label. */
const OPEN_DASHED_LABEL = /-{1,5} ?B(?:E(?:G(?:I(?:N(?:\s(?:[A-Z0-9]+\s){0,3}(?:PRIVATE\s(?:KE?)?|[A-Z0-9]*))?)?)?)?)?$/

const BASE64_CHAR = /[A-Za-z0-9+/=]/

/** A run of base64 characters this long or longer right after a label with no
 *  dashes is a key body. A body line is far longer (64 characters in PEM, 70 in
 *  OpenSSH), and so is a body written on one line, while a word this long is
 *  rare and masking one is safe. */
const BODY_RUN_CHARS = 16

/** A header line's name, which a legacy encrypted key (Proc-Type, DEK-Info), a
 *  PGP key (Version, Comment) and an SSH2 key (Comment) put before the body. */
const HEADER_NAME_CHAR = /[A-Za-z0-9-]/

/** What the label with no dashes that ends at *end* starts. After any spaces or
 *  tabs and one optional ':' or '=', it is 'block' when closing dashes, a line
 *  break (any other whitespace character, or one written as an escape such as
 *  '\n' or '\r\n'), a body run (`BODY_RUN_CHARS`) or a header name and its ':'
 *  follows, 'open' while the text ends before that is known, and 'prose' once
 *  it cannot become one. */
function bareLabelStarts(text: string, end: number): 'block' | 'open' | 'prose' {
  let i = end
  while (text[i] === ' ' || text[i] === '\t') i++
  if (text[i] === ':' || text[i] === '=') {
    i++
    while (text[i] === ' ' || text[i] === '\t') i++
  }
  if (i === text.length) return 'open'
  if (text[i] === '-' || SPACE.test(text[i])) return 'block'
  if (text[i] === '\\') {
    while (text[i] === '\\') i++
    if (i === text.length) return 'open'
    return text[i] === 'n' || text[i] === 'r' ? 'block' : 'prose'
  }
  let run = i
  while (run < text.length && BASE64_CHAR.test(text[run])) run++
  if (run - i >= BODY_RUN_CHARS) return 'block'
  let name = i
  while (name < text.length && HEADER_NAME_CHAR.test(text[name])) name++
  if (name > i && text[name] === ':') return 'block'
  return (run === text.length && run > i) || (name === text.length && name > i) ? 'open' : 'prose'
}

/** Where the block whose *label* ends at *from* ends: after the END line with
 *  the same label and its dashes, or at the end of the text while that END has
 *  not arrived. */
function blockEnd(text: string, from: number, label: string): number {
  for (let i = text.indexOf('END', from); i !== -1; i = text.indexOf('END', i + 1)) {
    if (SPACE.test(text[i + 3] ?? '') && text.startsWith(label, i + 4)) {
      let end = i + 4 + label.length
      while (text[end] === '-') end++
      return end
    }
  }
  return text.length
}

/** *text* with every private-key block masked, from its label (and the dashes
 *  before it) through the END line with the same label, or through the end of
 *  the text while that END has not arrived. The shared mask hides only an RSA,
 *  DSA, EC or OPENSSH header line, never the key under it. A label with its
 *  dashes starts a block whatever follows it. A label with no dashes, as in a
 *  block written without them, starts one only when closing dashes, a line
 *  break, a key body or a header line follows it (`bareLabelStarts`), so a
 *  label named in prose shows. Until that is known, and while a label with
 *  its dashes is still arriving (`OPEN_DASHED_LABEL`), the text is masked from
 *  the label to its end, so no streamed state shows a body: a body only
 *  follows a whole label. A blank line inside the block, after the Proc-Type
 *  and DEK-Info headers of a legacy encrypted key, is masked with it. The
 *  placeholder holds no line break, space, ':' or '@', so it cannot make a
 *  blank line or give a URL's user-info its ':' or '@'.
 *
 *  shortcut: a label with its dashes named in prose with no END masks the
 *  rest of the burst, and so does a list item that starts with "- BEGIN …
 *  PRIVATE KEY". End the block where its key body stops if that is reported.
 *
 *  shortcut: a label with no dashes that a word or a mark follows on its line
 *  is prose even when a body comes later on that line, as in a key whose lines
 *  are run together after "BEGIN PRIVATE KEY (base64)". Look past such a word
 *  for a body run if that is reported. */
function withoutKeyBlocks(text: string): string {
  let out = ''
  let last = 0
  KEY_LABEL.lastIndex = 0
  for (let m = KEY_LABEL.exec(text); m !== null; m = KEY_LABEL.exec(text)) {
    const labelEnd = m.index + m[0].length
    if (m[1] === undefined && bareLabelStarts(text, labelEnd) === 'prose') continue
    out += `${text.slice(last, m.index)}[REDACTED]`
    last = blockEnd(text, labelEnd, m[2])
    KEY_LABEL.lastIndex = last
  }
  const open = OPEN_DASHED_LABEL.exec(text.slice(last))
  return open === null ? out + text.slice(last) : `${out}${text.slice(last, last + open.index)}[REDACTED]`
}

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
 *  block is masked (`withoutKeyBlocks`), then the mask the status line gives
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
  const masked = sanitizeLlmOutput(withoutKeyBlocks(text))
  const newest = paragraphBefore(masked, masked.length)
  let line = maskedPart(newest.body)
  if (!SPACE.test(text.slice(-1))) line = withoutUnfinishedRun(line)
  if (line.trim().length < MIN_PARAGRAPH_CHARS && newest.start > 0) {
    const before = paragraphBefore(masked, newest.start).body
    if (before) line = maskedPart(before)
  }
  return clampActivityText(line, THOUGHT_MAX_CHARS)
}
