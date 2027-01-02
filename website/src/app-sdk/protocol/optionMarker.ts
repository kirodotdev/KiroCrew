import { GATEWAY_SPACE_CLASS, gatewayStrip } from './gatewayText'
import { closedFenceSpans } from './keepVisibleMarker'

// Canonical [OPTION(S):] follow-up-pill marker regex — the single source of truth
// for the frontend, mirroring the backend's ReDoS-hardened OPTIONS_RE_LINE
// (src/kiro_crew/constants.py). Import this instead of hand-rolling a copy so the
// grammar can't drift between the dashboard's several parsers.
//
// The tempered body matches any run of characters in which no alternative begins a
// fresh `[OPTION(S):` marker — both bracket forms carry that guard — which gives
// three properties:
//   1. a label may itself contain a closer, so the block does not end at the FIRST
//      one (so "[OPTIONS: a] | b]]" → ["a]", "b]"]) — but it is admitted
//      CONDITIONALLY, not freely: see #9284 below for the rule and why an
//      unconditional `]` ran the body past the marker and deleted prose;
//   2. two same-line markers can't merge into one garbage label — including a
//      NESTED head, which the pair form's own `(?!OPTIONS?:)` is what preserves;
//   3. it fails in O(1) per `[OPTIONS:` prefix instead of rescanning the line, so
//      untrusted model output with thousands of `[OPTIONS:` prefixes can't drive
//      quadratic (ReDoS-class) backtracking in the synchronous render path.
// The marker must END ITS LINE (`\][ \t]*$` with the `m` flag) — a trailing note,
// question, or diff on later lines is left intact. `i` = case-insensitive OPTION(S);
// `g` = take the LAST marker / strip all. Group 1 = optional "S"; group 2 = labels.
//
// The optional `(?:\([^\s()]*\))?` after the `]` tolerates a stray markdown-link
// close that models sometimes append, e.g. `[OPTIONS: A | B](OPTIONS)`. Without it
// that suffix (a) breaks the end anchor so the marker leaks unparsed and (b) forms a
// valid `[label](url)` link, so the dashboard renders the whole thing as a purple
// link instead of buttons. The `(` must abut the `]` (no gap), so real trailing
// prose or a spaced `] (note)` still fails the anchor and is preserved. The group is
// OUTSIDE the label capture, so choices are unaffected — and because the regex is
// used with `replace`, the stray `(...)` is stripped from the displayed text too.
// The inner class is `[^\s()]` (not `[^)\n]`) so it shares no character with the
// trailing `[ \t]*` — that keeps the group unambiguous and ReDoS-safe (mirrors the
// backend OPTIONS_RE_LINE). The real tic contains no whitespace, so nothing is lost.
//
// The closing-bracket class (ASCII `]` plus the fullwidth / CJK lookalikes
// `】` U+3011, `］` U+FF3D, `〕` U+3015) mirrors the backend's `MARKER_CLOSERS`. The prompt only ever specifies ASCII `]`, but a
// model intermittently substitutes a lookalike, and a single wrong codepoint
// breaks the end anchor — the marker then leaks into the message as literal text
// and the turn silently loses its pills. Each closer is PAIRED POSITIONALLY with
// an opener (`[`<->`]`, `【`<->`】`, `［`<->`］`, `〔`<->`〕`), mirroring the
// backend's `MARKER_OPENERS`: the matched-pair body emits one alternative per
// pair and closes on THAT pair's closer alone, so `[OPTIONS: 【x】 | Skip]` parses
// exactly as `[OPTIONS: [x] | Skip]` while a MISMATCHED pair (`【 … ]`) has no
// pair parse and declines. ReDoS profile stays linear because every negated class
// in the body excludes EVERY bracket — all four openers and all four closers — so
// an opener is never also an ordinary character, a failed pair attempt scans at
// most to the next bracket, and a run of the same opener costs one failed attempt
// per character (the bare-opener alternative then takes it). The class shares no
// character with the trailing `[ \t]*`, and the body
// excludes every closer from its negated class and readmits them in exactly
// TWO tempered places (below) — as each matched-pair form's closing atom (one
// closer per pair), and via the continuation lookahead (the full class). A
// widening of this class has to be re-audited against both; the pair forms hold
// the deciding lookahead, so they are the ones not to skip.
//
// A CLOSER MUST BE MATCHED, OR CONTINUE THE LABEL LIST (#9284). A label may
// legitimately carry a closer (`[OPTIONS: Alpha ] | Bravo ]]` is a supported,
// tested shape), so the body has to admit one — but admitting it UNCONDITIONALLY
// (the old `[^[\n]`, which includes `]`) made the body run to the LAST closer in
// range instead of the first plausible one. An ordinary final line that mentions
// a bracket after the marker then matched across BOTH — `Use [OPTIONS: A | B]
// then check arr[0]` matched whole — and since the marker is removed by
// `replace`, the sentence vanished from the message and came back as a pill
// label. So the body now admits a closer under either of two conditions, because
// neither alone separates the three shapes that matter:
//
//   [OPTIONS: Fix [x] logging | Skip]        MATCHED by an earlier `[` -> parses
//   [OPTIONS: Alpha ] | Bravo ]]            list CONTINUES after it   -> parses
//   Use [OPTIONS: A | B] then check arr[0]  neither                   -> declined
//
// The second is exactly the rule `CONTINUES_LABELS_RE` below already applies to
// the STREAMING probe, now applied by the grammar too, so the two stop answering
// the same question differently. The first is required by `Fix [x] logging`,
// which the backend's `test_parse_options.py` pins as a supported shape outright.
// The two are kept DISJOINT by what follows the closer — the matched form
// requires that its closer NOT be followed by a separator or another closer,
// which is precisely when the continuation form applies — so no span has two
// parses and the body stays linear despite two bracket alternatives.
//
// RESIDUAL COST: every shape given up is a closer that satisfies NEITHER half and
// has ordinary words after it, where the input is genuinely indistinguishable from
// "marker ended, prose followed". There is more than one way to be that closer,
// and all of them parsed on the old body:
//
//   [OPTIONS: Fix ]x logging | Skip]             unmatched — no opener at all
//   [OPTIONS: Fix list[dict[str, Any]] now | S]  nesting deeper than one level
//   [OPTIONS: 见【表1] 说明 | 跳过]                 a MISMATCHED pair — `【` pairs
//                                                with `】`, never with `]`
//
// All fail toward a VISIBLE marker, not toward deleted prose, and that asymmetry
// is what makes them affordable. A MATCHED lookalike pair (`[OPTIONS: 【x】 |
// Skip]`) is NOT a cost — it parses, because `MARKER_OPENERS` pairs `【` with
// `】`. Making the remaining shapes parse means matching brackets to arbitrary
// depth, or pairing openers with closers this grammar keeps unpaired. The
// separator-tail form (`…| Wait], details in CHANGELOG[1]`) is NOT reachable by
// this rule: `], ` does continue the list, by the same rule that makes
// `[OPTIONS: Alpha ], Bravo]` legal. What decides it is the TERMINATOR GATE below,
// reaching it from the other end — the `[` of `CHANGELOG[1]` is the opener whose
// partner would end the marker, so the line is declined and left whole.
//
// A BARE OPENER MAY NOT BE THE ONE WHOSE PARTNER CLOSER ENDS THE MARKER. The bare
// form exists so a stray opener does not sink a whole marker, but it also admitted
// the opener in a marker the model never closed — `[OPTIONS: A | B then check
// arr[0]`, where the only closer belongs to `arr[0]`. The body ran on through the
// prose, that `]` became the terminator, and since the marker is removed by
// `replace` the line left the message and came back as the pill label
// `B then check arr[0`.
//
// No rule over bracket structure can separate the two: reduced to skeletons,
// `[OPTIONS: Fix | Skip [x logging]` and `[OPTIONS: A | B then check arr[0]` are
// the same string. The discriminator is where the opener sits relative to the END,
// so the bare form is refused when nothing but ordinary text lies between it and a
// closer at the end anchor. Crossing `|` clears it — the opener is inside a label
// and the list continues past it, which is what keeps the pinned stray-opener
// shape — and so does another bracket, because some other form owns that closer.
// `,` does NOT clear it: a comma is only the fallback separator, and inside brackets
// it is ordinary punctuation (`dict[str, Any]`), so a scan that stopped there would
// halt before the closer and let the shape through.
//
// MARKDOWN WRAPPERS (#9110): a model sometimes wraps the whole marker line in
// inline code or emphasis — `` `[OPTIONS: A | B]` `` or `**[OPTIONS: A | B]**`.
// The wrapper character lands AFTER the closer, breaks the end anchor, and the
// marker leaks as literal (code-styled) text while the turn loses its pills —
// the same class of tic as the stray `](OPTIONS)` suffix above. The grammar
// absorbs a wrapper run of `` ` `` / `*` / `_` up to 3 long (`***` is the
// longest CommonMark emphasis run; 4+ is not a wrapper): LEADING only at line
// start after optional indent (so emphasis belonging to preceding prose, like
// `**Choose:** [OPTIONS: …]`, is never eaten — the marker still parses, the
// emphasis stays), TRAILING only when the marker itself OPENED one: the first
// alternation branch requires a NONEMPTY leading run (`{1,3}`) before it may
// absorb a trailing run; the second branch is the pre-widening grammar, byte
// for byte, for bare and mid-line markers. That balanced requirement is the
// invariant that keeps every wrapper-shaped piece of enclosing Markdown
// intact at once: a mid-line code span's closer (`` `Use [OPTIONS: A | B]` ``),
// and a MULTILINE emphasis closer (`**Choose one\n[OPTIONS: A | B]**`) — under
// CommonMark flanking rules a run at line start can only OPEN emphasis, so a
// leading run is safely the marker's own, while a trailing run without one
// belongs to the prose and must survive the strip. Leading-only still parses
// (nothing follows the closer, so nothing can be stolen); trailing-only
// renders literally, as it did before the widening. JS has no conditional
// groups, hence the alternation: groups 1/2 are the anchored-wrapped branch's
// (S, labels), groups 3/4 the bare branch's — exactly one pair is defined per
// match, so read `m[1] ?? m[3]` / `m[2] ?? m[4]` (parseOptions does). ReDoS
// profile unchanged: each branch is the proven linear shape, a position is
// attempted against at most both, and the wrapper class shares no character
// with the indent/trailing `[ \t]*`.
// Mirrors the backend's MARKER_WRAPPERS + `(?(lwrap)...)` conditional
// (constants.py).
// MODULE-PRIVATE, and deliberately so: this pattern finds CANDIDATE markers, and a
// candidate is not yet a marker. Whether its terminating closer is really its own
// cannot be decided here — see `labelsHaveUnmatchedOpener` below — so handing the pattern
// out would hand out a way to skip that decision. `findOptionMarkers`,
// `findLastOptionMarker` and `stripOptionMarkers` are the API; they apply both halves
// and clone the regex internally, which also retires the `lastIndex` hazard that used
// to be every caller's problem.
const OPTION_MARKER_RE =
  /(?:^[ \t]*[`*_]{1,3}\[OPTION(S)?:((?:\[(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\](?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\u3010(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\u3011(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\uFF3B(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\uFF3D(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\u3014(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\u3015(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|[[\u3010\uFF3B\u3014](?!OPTIONS?:)|[\]\u3011\uFF3D\u3015](?=[ \t]*[|,]|[\]\u3011\uFF3D\u3015])|[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n])*)[\]\u3011\uFF3D\u3015](?:\([^\s()]*\))?[`*_]{0,3}|\[OPTION(S)?:((?:\[(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\](?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\u3010(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\u3011(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\uFF3B(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\uFF3D(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|\u3014(?!OPTIONS?:)[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n]*\u3015(?![ \t]*[|,]|[\]\u3011\uFF3D\u3015])|[[\u3010\uFF3B\u3014](?!OPTIONS?:)|[\]\u3011\uFF3D\u3015](?=[ \t]*[|,]|[\]\u3011\uFF3D\u3015])|[^[\u3010\uFF3B\u3014\]\u3011\uFF3D\u3015\n])*)[\]\u3011\uFF3D\u3015](?:\([^\s()]*\))?)[ \t]*$/gim

/** The pattern's source text, for the tests that pin its shape.
 *
 *  A string, not a regex, on purpose: a shape pin needs the characters, and handing
 *  back something callable would reopen the bypass the pattern's privacy closes. */
export const OPTION_MARKER_PATTERN_SOURCE = OPTION_MARKER_RE.source

/** Whether `labels` leave an opener unclosed, so the terminator is not theirs.
 *
 * The pattern finds candidates; this decides which candidates are markers, and it is
 * the whole reason the pattern is private. An unmatched opener means the closer the
 * pattern took as the terminator is really that opener's partner — so the marker was
 * never closed.
 *
 * What it prevents: `[OPTIONS: A | B then check arr[0]`, where the only closer
 * belongs to `arr[0]`. The body ran on through the prose, that `]` became the
 * terminator, and since the marker is removed by `replace` the line left the message
 * and came back as the pill label `B then check arr[0`.
 *
 * The pattern cannot do it: balance is not a regular language at unbounded depth, so
 * a lookahead sees one nesting level and `list[dict[str, int]]` defeats a one-level
 * rule, `a[b[c[d]]]` a two-level one.
 *
 * The rule is TOTAL — no separator escape hatch. An earlier form accepted an
 * unmatched opener when a `|` followed it; that hatch was defeated three times, most
 * recently by a `|` INSIDE the unmatched bracket (`dict[str | int]`), and each time
 * the shape it readmitted was structurally identical to the one it was meant to
 * protect. THE COST is exactly one shape: `[OPTIONS: Fix [x logging | Skip]`, a label
 * carrying an unclosed `[`, no longer parses — it renders as visible text, which is
 * the direction every cost in this grammar fails in.
 *
 * An unmatched CLOSER is ignored: a label may legitimately carry one
 * (`[OPTIONS: Alpha ] | Bravo ]]` is supported and tested).
 *
 * Openers are TYPED, not fungible. `【` pairs with `】` and nothing else, so a closer
 * pops only the opener it partners; a closer of another kind is ignored exactly like
 * an unmatched one. Counting every closer against every opener admitted
 * `[OPTIONS: A 【x] | B]` — the `]` after `x` closed the `【` on the count and a label
 * with a half-open lookalike pair rendered as options. Under typed pairing that `【`
 * is still open at the terminator, the bare-opener shape, and the candidate declines.
 *
 * Mirrors `_marker_labels_have_unmatched_opener` in `constants.py`. */
const PAIR_OPENERS = '[【［〔'
const PAIR_CLOSERS = ']】］〕' // index-aligned with PAIR_OPENERS

export function labelsHaveUnmatchedOpener(labels: string): boolean {
  const open: number[] = []
  for (const ch of labels) {
    const o = PAIR_OPENERS.indexOf(ch)
    if (o >= 0) {
      open.push(o)
      continue
    }
    const c = PAIR_CLOSERS.indexOf(ch)
    if (c >= 0 && open.length > 0 && open[open.length - 1] === c) open.pop()
  }
  return open.length > 0
}

/** The labels of a candidate match. Groups 1/2 belong to the wrapped branch, 3/4 to
 *  the bare one, and exactly one pair is defined per match. */
function labelsOf(match: RegExpMatchArray): string {
  return (match[2] ?? match[4]) ?? ''
}

/** Most words a comma-separated part may have and still be its own choice: the
 *  option-label guidance's length cap. */
const COMMA_CHOICE_MAX_WORDS = 8

/** A run of whitespace as Python's `str.split()` reads it, so a word count agrees with the
 *  gateway's `option_labels`. */
const WORD_GAP_RE = new RegExp(`[${GATEWAY_SPACE_CLASS}]+`)

/** Whether a comma-separated part reads as a label of its own: a capital first letter,
 *  few words. */
const commaChoice = (part: string): boolean =>
  /^\p{Lu}/u.test(part) && part.split(WORD_GAP_RE).length <= COMMA_CHOICE_MAX_WORDS

/** The choices a matched marker OFFERS, in the order the agent listed them.
 *
 * Exported so `parseOptions` and `stripMarkersForDisplay` cannot disagree about it: two
 * copies of this split are how an empty `[OPTIONS:]` counted as its own renderer while
 * offering nothing.
 *
 * `|` separates choices when present. Otherwise the text splits at its commas only when
 * every part is a short label with a capital first letter (`Merge, Rebase, Hold`); a
 * choice written as a sentence (`Updated it, check the install`) stays one pill.
 * Mirrors `option_labels` in `option_marker_scan.py`; `test/fixtures/option_label_corpus.json`
 * pins the two together. */
export function optionsOf(match: RegExpMatchArray): string[] {
  const labels = labelsOf(match)
  // Python's `str.strip()`, not `trim()`: the two disagree on U+FEFF and U+001C-U+001F,
  // and a part's first character decides whether the text splits.
  if (labels.includes('|')) return labels.split('|').map(gatewayStrip).filter(Boolean)
  const parts = labels.split(',').map(gatewayStrip).filter(Boolean)
  return parts.every(commaChoice) ? parts : [gatewayStrip(labels)]
}

/** The marker heads, longest first so `[OPTIONS:` is not read as `[OPTION:` plus `S`.
 *  Protocol tokens, not UI copy: spelled lower-case, the token shape the i18n lint already
 *  excludes, and `headAt` folds the case. */
const markerHeads = ['[options:', '[option:']
const HEAD_FRAME = -1 // a stack frame for a marker HEAD; no opener index is negative

/** Length of the head at `i`, in any casing, else 0.
 *
 * Each character is compared with both ASCII cases, as the `i` flag does without `u`, so a
 * letter whose upper case is ASCII only by folding (`ı`, `ſ`) does not make a head. */
function headAt(text: string, i: number): number {
  for (const head of markerHeads) {
    let k = 0
    while (k < head.length && (text[i + k] === head[k] || text[i + k] === head[k].toUpperCase())) k++
    if (k === head.length) return k
  }
  return 0
}

/** The characters at which the `m`-flag anchors start and end a line. */
const isLineBreak = (ch: string | undefined): boolean =>
  ch === '\n' || ch === '\r' || ch === '\u2028' || ch === '\u2029'

const openerIndex = (ch: string | undefined): number => (ch ? PAIR_OPENERS.indexOf(ch) : -1)
const closerIndex = (ch: string | undefined): number => (ch ? PAIR_CLOSERS.indexOf(ch) : -1)

/** Whether the closer at `i` is label text because the list goes on after it.
 *
 * It goes on when another closer follows at once, or a `|` after blanks. A `,` is also prose
 * punctuation, so it counts only when the next bracket on the line is a closer:
 * `Use [OPTIONS: A | B], then pick [OPTIONS: Yes | No]` ends at the first `]`. */
function closerContinues(text: string, i: number): boolean {
  let j = i + 1
  if (closerIndex(text[j]) >= 0) return true
  while (text[j] === ' ' || text[j] === '\t') j++
  if (text[j] === '|') return true
  if (text[j] !== ',') return false
  for (j++; j < text.length && !isLineBreak(text[j]); j++) {
    if (closerIndex(text[j]) >= 0) return true
    if (openerIndex(text[j]) >= 0) return false
  }
  return false
}

/** Past the stray link close a model may append to a closer (`](OPTIONS)`), else `j`.
 *  The same shape the pattern's tail allows: no whitespace or parenthesis inside. */
function afterLinkClose(text: string, j: number): number {
  if (text[j] !== '(') return j
  let k = j + 1
  while (k < text.length && text[k] !== '(' && text[k] !== ')' && text[k].trim() !== '') k++
  return text[k] === ')' ? k + 1 : j
}

/** `text[start, end)` as a marker, when the pattern matches exactly that span and its labels
 *  balance; else null. The span holds no line break, so the pattern's `$` is its end. */
function markerSpanning(text: string, start: number, end: number): RegExpMatchArray | null {
  const span = text.slice(start, end)
  const m = new RegExp(OPTION_MARKER_RE).exec(span)
  if (!m || m.index !== 0 || m[0].length !== span.length) return null
  if (labelsHaveUnmatchedOpener(labelsOf(m))) return null
  m.index = start
  m.input = text
  return m
}

/** Each backtick run in `text[start, end)`, by start: its length and its span's end.
 *
 * A run of N backticks opens an inline code span that closes at the next run of exactly N,
 * as Markdown reads it. The span's end is the index past that closing run, or -1 when no such
 * run follows before `end`, so the run is plain text. A backslash escapes only a run's first
 * backtick: that backtick is plain text and the N-1 after it may open a span. The whole run still
 * closes one, because a backslash inside code is literal. */
function codeSpans(text: string, start: number, end: number): Map<number, [number, number]> {
  const runs: [number, number, boolean][] = []
  let slashes = 0
  for (let i = start; i < end; ) {
    if (text[i] !== '`') {
      slashes = text[i] === '\\' ? slashes + 1 : 0
      i++
      continue
    }
    let j = i + 1
    while (j < end && text[j] === '`') j++
    runs.push([i, j - i, slashes % 2 === 1])
    slashes = 0
    i = j
  }
  const spans = new Map<number, [number, number]>()
  const nextClose = new Map<number, number>()
  for (let r = runs.length - 1; r >= 0; r--) {
    const [pos, width, escaped] = runs[r]
    if (escaped) {
      spans.set(pos, [1, -1])
      if (width > 1) spans.set(pos + 1, [width - 1, nextClose.get(width - 1) ?? -1])
    } else {
      spans.set(pos, [width, nextClose.get(width) ?? -1])
    }
    nextClose.set(width, pos + width)
  }
  return spans
}

/** The markers that run up to the line-final marker `last` on its line, or null when `last`
 *  sits inside an earlier head that never closed.
 *
 * The pattern needs the line end, so it finds only the LAST marker of
 * `Body [OPTIONS: A] [OPTIONS: B]`. This walks the line once, left to right, with a stack of
 * brackets typed by `PAIR_OPENERS` / `PAIR_CLOSERS`:
 *   - outside every head, an inline code span (`codeSpans`) is skipped whole, so the head in
 *     ``The `[OPTIONS:` line goes last. [OPTIONS: A | B]`` is code, not a head; inside a head,
 *     backticks are label text, as the label grammar reads them;
 *   - a head opens a HEAD frame; a pair opener opens its own frame;
 *   - a closer pops a pair frame only of its own type;
 *   - a closer pops a HEAD frame unless the list goes on after it (`closerContinues`).
 * When an outermost head closes and blanks then another head follow, that span is a sibling,
 * held to the same pattern and balance check as `last`. Siblings count only as an unbroken
 * run that ends where `last` starts. Anything else on the line leaves them as written. */
function markersBefore(text: string, last: RegExpMatchArray): RegExpMatchArray[] | null {
  const end = last.index ?? 0
  let i = end
  while (i > 0 && !isLineBreak(text[i - 1])) i--
  const stack: number[] = []
  let depth = 0
  let head = -1
  let run: RegExpMatchArray[] = []
  let runEnd = -1
  const spans = codeSpans(text, i, end)
  for (; i < end; i++) {
    const span = depth === 0 && text[i] === '`' ? spans.get(i) : undefined
    if (span) {
      i = (span[1] >= 0 ? span[1] : i + span[0]) - 1
      continue
    }
    const h = text[i] === '[' ? headAt(text, i) : 0
    if (h > 0) {
      if (depth > 0 || i !== runEnd) run = []
      if (depth === 0) head = i
      stack.push(HEAD_FRAME)
      depth++
      i += h - 1
      continue
    }
    const o = openerIndex(text[i])
    if (o >= 0) {
      stack.push(o)
      continue
    }
    const c = closerIndex(text[i])
    if (c < 0 || stack.length === 0) continue
    const top = stack[stack.length - 1]
    if (top !== HEAD_FRAME) {
      if (top === c) stack.pop()
      continue
    }
    if (closerContinues(text, i)) continue
    stack.pop()
    depth--
    if (depth > 0) continue
    let next = afterLinkClose(text, i + 1)
    while (text[next] === ' ' || text[next] === '\t') next++
    const sibling = headAt(text, next) > 0 ? markerSpanning(text, head, next) : null
    if (sibling) {
      run.push(sibling)
      runEnd = next
    } else {
      run = []
      runEnd = -1
    }
  }
  if (depth > 0) return null
  return runEnd === end ? run : []
}

/** Whether `line` opens a block quote (`>`) or a list item (`-`, `*`, `+`, `1.` or `1)` then a
 * space or tab), after at most three spaces. Mirrors the backend's `opens_quote_or_item`. */
function opensQuoteOrItem(line: string): boolean {
  let i = 0
  while (line[i] === ' ') i++
  if (i > 3) return false
  if (line[i] === '>') return true
  let j = i
  while (j < line.length && line[j] >= '0' && line[j] <= '9') j++
  let mark = -1
  if (j === i && (line[i] === '-' || line[i] === '*' || line[i] === '+')) mark = i + 1
  if (j > i && j - i < 10 && (line[j] === '.' || line[j] === ')')) mark = j + 1
  return mark > 0 && (line[mark] === ' ' || line[mark] === '\t')
}

/** What reads as blank after a quoted marker line. Mirrors the backend's `BLANKS`. */
const BLANKS =
  ' \t\v\f\x1c\x1d\x1e\x1f\x85\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005' +
  '\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000\n\r\u2028\u2029'

/** Whether `text` holds nothing but `BLANKS` and whole `<!-- ... -->` lines, which a reader
 * does not see. Mirrors the backend's `comments_only`. */
function commentsOnly(text: string): boolean {
  let at = 0
  while (at <= text.length) {
    let stop = at
    while (stop < text.length && !isLineBreak(text[stop])) stop++
    let first = at
    while (first < stop && BLANKS.includes(text[first])) first++
    let last = stop
    while (last > first && BLANKS.includes(text[last - 1])) last--
    const body = text.slice(first, last)
    if (body && !(body.startsWith('<!--') && body.indexOf('-->', 4) === body.length - 3)) {
      return false
    }
    at = stop + 1
  }
  return true
}

/** Whether the marker at `start`..`end` sits on a block quote or list item line that more
 * reply text follows: a quote of a marker, not the reply's footer. Blanks and comments are
 * not more reply text (`commentsOnly`). */
function quotedWithTextAfter(text: string, start: number, end: number): boolean {
  let lineStart = start
  while (lineStart > 0 && !isLineBreak(text[lineStart - 1])) lineStart--
  let lineEnd = end
  while (lineEnd < text.length && !isLineBreak(text[lineEnd])) lineEnd++
  if (lineEnd === text.length || !opensQuoteOrItem(text.slice(lineStart, lineEnd))) return false
  return !commentsOnly(text.slice(lineEnd))
}

/** Marker heads one message may carry before EVERY marker in it is refused, which bounds
 *  the per-message work. */
const HEAD_CAP = 256

/** Every marker in `content` whose terminator is its own, in order.
 *
 * The pattern finds each line's final candidate; `markersBefore` decides the rest of that
 * line. A line is accepted or refused whole: when its final candidate is refused, nothing on
 * it is a marker, so `[OPTIONS: A] [OPTIONS: B then arr[0]` keeps both as written.
 * Siblings join only when the final marker offers a label, as on every channel. Labels that
 * cross a line break are refused too, since the pattern's body stops only at `\n`. A line
 * inside a closed code fence is code, so nothing on it is a marker (`closedFenceSpans`), and
 * so is a block quote or list item line that more reply text follows (`quotedWithTextAfter`). */
export function findOptionMarkers(content: string): RegExpMatchArray[] {
  if ([...content.matchAll(new RegExp(HEAD_RE))].length > HEAD_CAP) return []
  const out: RegExpMatchArray[] = []
  let fenced: [number, number][] | null = null
  let at = 0
  for (const m of content.matchAll(new RegExp(OPTION_MARKER_RE))) {
    if (fenced === null) fenced = closedFenceSpans(content)
    const start = m.index ?? 0
    while (at < fenced.length && fenced[at][1] <= start) at++
    if (at < fenced.length && fenced[at][0] <= start) continue
    if (quotedWithTextAfter(content, start, start + m[0].length)) continue
    const labels = labelsOf(m)
    if (labelsHaveUnmatchedOpener(labels) || [...labels].some(isLineBreak)) continue
    const before = markersBefore(content, m)
    if (!before) continue
    if (optionsOf(m).length > 0) out.push(...before)
    out.push(m)
  }
  return out
}

/** The LAST accepted marker, which is the one whose options a turn offers. */
export function findLastOptionMarker(content: string): RegExpMatchArray | null {
  const all = findOptionMarkers(content)
  return all.length > 0 ? all[all.length - 1] : null
}

/** `content` with every accepted marker removed, refused candidates left in place.
 *
 * Refused text staying visible is the point: a candidate this declines is prose the
 * user should still see, and deleting it is the defect the check exists to prevent. */
export function stripOptionMarkers(content: string): string {
  const parts: string[] = []
  let cursor = 0
  for (const m of findOptionMarkers(content)) {
    const start = m.index ?? 0
    parts.push(content.slice(cursor, start))
    cursor = start + m[0].length
  }
  parts.push(content.slice(cursor))
  return parts.join('')
}

/** `content` as a surface should DISPLAY it: accepted markers removed, UNLESS removing them
 *  would leave the user nothing to read.
 *
 * A marker that renders a pill may empty its row, as the pills carry it. A marker that
 * renders nothing is kept: raw syntax the user can read and search beats a row that silently
 * holds nothing. Both the transcript and the search index call THIS, so the two cannot drift.
 *
 * The predicates that MEASURE a row (`hasOptionsMarker`, `substantiveLength`) keep calling
 * `stripOptionMarkers`: a marker retained for display is still not substance of its own. */
export function stripMarkersForDisplay(content: string): string {
  const stripped = stripOptionMarkers(content)
  if (stripped.trim() !== '') return stripped
  // The LAST marker supplies the pills, so it alone decides whether anything renders: an
  // earlier `[OPTIONS: A]` must not vouch for a trailing `[OPTIONS:]` that offers none.
  const renders = findLastOptionMarker(content)
  return renders && optionsOf(renders).length > 0 ? stripped : content
}

/** The closing brackets the marker pattern accepts — ASCII plus the CJK lookalikes.
 *  Module-private and used with matchAll only (to take the LAST closer in the
 *  probed body), so the g-flag `lastIndex` hazard never applies. */
const CLOSER_RE = /[\]\u3011\uFF3D\u3015]/g

/** What follows the LAST closer when the label list is still being written.
 *
 * A label may legitimately contain a closer (`[OPTIONS: Alpha ] | Bravo ]]` is a
 * supported, tested shape), so a closer alone does not mean the marker ended. The
 * label grammar is separator-joined, so a run of labels that CONTINUES resumes
 * with `|` (or `,`) after that closer. Anything else — ordinary words — means the
 * marker closed and prose followed it on the same line, which is the shape
 * OPTION_MARKER_RE deliberately declines to parse and which must therefore stay
 * visible. Without this discriminator the two failure modes trade places: keying
 * on "any closer arrived" releases a bracket-bearing label back into the prose,
 * and cutting unconditionally hides a genuine sentence like
 * `Explain the literal [OPTIONS:] syntax here` for the rest of the turn. */
const CONTINUES_LABELS_RE = /^[ \t]*[|,]/

/** A COMPLETE head in any casing. Two fixed literals under one optional `S`, so
 *  it cannot backtrack. Module-private and used with matchAll only (to take the
 *  LAST head in the probed tail), so the g-flag `lastIndex` hazard never applies. */
const HEAD_RE = /\[OPTIONS?:/gi

/** One Markdown wrapper character — mirrors OPTION_MARKER_RE's wrapper class. */
const WRAP_CHAR_RE = /[`*_]/

/** Start of a LINE-LEADING wrapper run abutting position `p` of `tail`, else `p`.
 *
 * The streaming counterpart to OPTION_MARKER_RE's optional leading-wrapper
 * group: a wrapped marker's head is located at its `[`, and cutting there
 * would leave the wrapper visible while the marker it belongs to is hidden.
 * The run must abut `p`, be at most 3 characters, and carry only indent before
 * it on the line — a mid-line wrapper belongs to prose (the completed regex
 * leaves it visible too, since its leading group is `^`-anchored) and a 4+ run
 * is not a wrapper. */
function wrapperStart(tail: string, p: number): number {
  let w = p
  while (w > 0 && p - w < 3 && WRAP_CHAR_RE.test(tail[w - 1])) w--
  if (w === p) return p
  return /^[ \t]*$/.test(tail.slice(0, w)) ? w : p
}

/** A head that is still being TYPED — every prefix of `[OPTIONS:` / `[OPTION:`,
 *  from the bare `[` up to the full head, spelled as nested optionals.
 *
 * A half-typed head is genuinely ambiguous: `[OPTION` can still become either
 * `[OPTIONS:` (a marker) or `[Optional]` (real prose). Casing is the only signal
 * available before the colon arrives, which is why these are two CASE-CONSISTENT
 * patterns rather than one `i`-flagged pattern: all-caps (the canonical form the
 * prompt specifies) or all-lower. That releases `[Optional]` after two characters
 * instead of holding it for eight. The cost is bounded and one-directional: a
 * mixed-case head like `[Options:` stays visible for the width of the head and is
 * then caught by HEAD_RE the moment its colon lands — whereas a false hold on
 * prose would swallow real content. HEAD_RE itself stays case-INSENSITIVE, because
 * a complete head is unambiguous in any casing. Both are anchored and non-global,
 * so `.test` on them is safe. */
const PARTIAL_HEAD_UPPER_RE = /^\[(?:O(?:P(?:T(?:I(?:O(?:N(?:S?:?)?)?)?)?)?)?)?$/
const PARTIAL_HEAD_LOWER_RE = /^\[(?:o(?:p(?:t(?:i(?:o(?:n(?:s?:?)?)?)?)?)?)?)?$/

/** How far back from the live edge stripPartialOptionMarker probes. A marker
 *  line is short, so this only ever clips pathological single-line output — and
 *  it keeps the per-frame cost constant however long the stream buffer grows. */
const TAIL_SCAN = 4096

/** Drop the whitespace a removed fragment sat behind, so the markdown renderer
 *  never sees a dangling blank line or trailing space where the marker was. */
function cutAt(text: string, idx: number): string {
  return text.slice(0, idx).trimEnd()
}

/**
 * Hide a marker that is only PARTIALLY streamed — the streaming counterpart to
 * OPTION_MARKER_RE.
 *
 * OPTION_MARKER_RE anchors on a closing bracket that ends the line, so it cannot
 * match a marker whose `]` has not arrived yet. During the reveal that leaves a
 * window (one to a few hundred deltas, i.e. the width of the marker line) where
 * the raw `[OPTIONS: Merge it now | Show me the d…` types itself out as prose
 * and then vanishes into pills at turn end. This suppresses the growing tail so
 * the marker is never visible in either form.
 *
 * An unterminated marker is by construction at the tail of the buffer, so only
 * the last line — clipped to TAIL_SCAN — is examined. The window is sliced FIRST
 * and the line break located inside it, so the probe cost is bounded by
 * TAIL_SCAN rather than by the buffer: a newline-free multi-megabyte stream would
 * otherwise make the `\n` search alone scan the whole buffer on every frame. Plain
 * indexOf on the bounded slice, not a regex scan of the content — linear, no
 * backtracking, no ReDoS surface added to the synchronous render path.
 *
 * Two shapes are recognized:
 *   1. a complete head whose marker is still being WRITTEN → cut at the head.
 *      "Still being written" is not "no closing bracket yet": a label may
 *      legitimately contain one, so the test is whether the label list continues
 *      after the last closer (see CONTINUES_LABELS_RE). A head whose marker
 *      closed and was followed by ordinary same-line prose is left alone — that
 *      prose is real content, and OPTION_MARKER_RE deliberately declines to
 *      parse that shape as a marker.
 *   2. mid-head, i.e. the tail is still a prefix of a head (`[`, `[OPT`,
 *      `[OPTIONS`) → cut at the `[`. Because a half-typed head is ambiguous with
 *      ordinary prose, this branch is doubly constrained: the `[` must open a
 *      line or follow whitespace (so `arr[0` is never touched), and the prefix
 *      casing must be consistent (see PARTIAL_HEAD_UPPER_RE).
 *
 * Cutting is safe in case 1 because `parseOptions` runs FIRST, so a head reaching
 * this function belongs to a marker that is not yet complete-and-line-final. A
 * same-line pair `[OPTIONS: A] [OPTIONS: B]` is consumed whole there, both markers.
 *
 * The residual limit, stated so it is not mistaken for an oversight: a label that
 * contains a closer AND continues with words rather than a separator
 * (`[OPTIONS: Fix ] logging | Skip`) is visible between that closer and the next
 * separator. Both alternatives are worse — keying on "a closer arrived" releases
 * the whole marker, and cutting unconditionally swallows a genuine sentence.
 *
 * Call this ONLY while a message is streaming. On a finished message an
 * unterminated marker is real content — prose that happens to discuss the
 * syntax, or a truncated turn — and must render as written.
 */
export function stripPartialOptionMarker(text: string): string {
  const from = Math.max(0, text.length - TAIL_SCAN)
  const window = text.slice(from)
  if (!window.includes('[')) return text
  const nl = window.lastIndexOf('\n')
  const start = from + nl + 1
  const tail = window.slice(nl + 1)
  if (!tail.includes('[')) return text

  let head = -1
  for (const m of tail.matchAll(HEAD_RE)) head = m.index
  if (head >= 0) {
    const body = tail.slice(head)
    let closer = -1
    for (const m of body.matchAll(CLOSER_RE)) closer = m.index
    // No closer yet, or the label list resumes after it → still being written.
    // A closer with only trailing blanks after it DOES reach here since #9284:
    // parseOptions now declines a marker whose interior closer is neither matched
    // nor continuing (`[OPTIONS: Fix ]x logging | Skip]`), so its final closer
    // arrives with nothing after it. Cutting is still the right branch — this is
    // reached only under the isStreaming gate (AssistantMessage.tsx), so the frame
    // is transient and the sealed render shows the marker as written.
    const rest = closer < 0 ? '' : body.slice(closer + 1)
    const forming = closer < 0 || rest.trim() === '' || CONTINUES_LABELS_RE.test(rest)
    return forming ? cutAt(text, start + wrapperStart(tail, head)) : text
  }

  const open = tail.lastIndexOf('[')
  // Walk back over a wrapper run abutting the `[` (≤3): `` `[OPT `` / `**[OPT`
  // is a marker-to-be. A LINE-LEADING run is cut with the head — the completed
  // OPTION_MARKER_RE strips it too. A mid-line run after whitespace stays
  // visible while the head behind it is hidden, again mirroring the completed
  // regex, whose leading-wrapper group is `^`-anchored.
  let run = open
  while (run > 0 && open - run < 3 && WRAP_CHAR_RE.test(tail[run - 1])) run--
  const lineLeading = /^[ \t]*$/.test(tail.slice(0, run))
  // The canonical marker opens its own line; the same-line variant the regex
  // also accepts still has a space before the `[` (or before its wrapper run).
  // Requiring that boundary costs the marker nothing and takes every in-word
  // bracket (`arr[0`, a footnote ref, `arr**[` behind a glued run) out of
  // scope entirely.
  if (!lineLeading && !/\s/.test(tail[run - 1] ?? '')) return text
  const frag = tail.slice(open)
  const partial = PARTIAL_HEAD_UPPER_RE.test(frag) || PARTIAL_HEAD_LOWER_RE.test(frag)
  return partial ? cutAt(text, start + (lineLeading ? run : open)) : text
}
