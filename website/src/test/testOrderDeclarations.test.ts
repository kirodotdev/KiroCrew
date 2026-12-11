/**
 * A test file whose cases pass only in the order they are written hides its
 * failures until a case runs alone or the order changes (`vitest -t`, a shuffled
 * run, a reordered edit). The usual cause is state loaded once per file: a
 * `React.lazy` chunk, a mock factory's load counter, a mode setup.ts flips. Each
 * case gets that state for itself instead (a fresh module graph via
 * `vi.resetModules()` plus a dynamic import, a wait for the lazy chunk), or a case
 * that changes it for the rest of the file moves to a file of its own.
 *
 * This scan fails, naming the file and line, when a test file says its cases
 * depend on their order ("cases above must run first", "MUST BE LAST"), or turns
 * shuffling off without saying why. A file that tests what one case leaves for
 * the next (vitestSpyRestore.test.ts) keeps `shuffle: false` with its reason
 * next to it.
 *
 * A `shuffle` property whose value starts with `false` is flagged unless a
 * comment gives a reason of at least three words, once markers such as TODO are
 * dropped. The comment is one the TypeScript parser reads as a comment, so a `//`
 * in a string, a template or JSX text never counts, and it sits in one of two
 * places: it starts on the option's own line, after any punctuation, or it is
 * part of the block of comments, each alone on its lines, that ends on the line
 * directly above the option. Two self-tests hold this against the line guard the
 * scan replaced: every line that guard flagged is still flagged, and every line
 * it accepted with a real reason in one of those places is still accepted.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import ts from 'typescript'

const WEBSITE = join(__dirname, '..', '..')
const ROOTS = ['src', 'integration']

/** Files allowed to keep an order declaration, each with the reason. Empty: add
 *  an entry only for a case no per-test setup can express. */
const EXEMPT: ReadonlyMap<string, string> = new Map()

const ORDER_DECLARATIONS: readonly RegExp[] = [
  /\bmust\s+(?:stay|be|run|come)\s+(?:first|last)\s+in\s+(?:this|the)\s+file\b/i,
  /\b(?:cases|tests)\s+(?:above|below)\s+must\s+run\s+(?:first|last|before|after)\b/i,
  /\bMUST BE (?:LAST|FIRST)\b/,
  /\b(?:the|this)\s+(?:last|first)\s+(?:case|test)\s+(?:must|has to)\b/i,
]

/** Markers for later work. They carry no reason of their own, so they are
 *  dropped before the words are counted. */
const MARKERS = /\b(?:TODO|FIXME|XXX|HACK)\b/gi
/** The fewest words, of two letters or more, a reason holds once markers and
 *  punctuation are gone. */
const MIN_REASON_WORDS = 3

function* walk(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules') continue
    const p = join(dir, name)
    if (statSync(p).isDirectory()) { yield* walk(p); continue }
    if (/\.test\.tsx?$/.test(name)) yield p
  }
}

interface Comment { text: string, startLine: number, endLine: number, alone: boolean }

/** Every comment in the file, read as trivia by the TypeScript parser, so a `//`
 *  inside a string, a template or a URL is never one. */
function commentsOf(file: ts.SourceFile): Comment[] {
  const seen = new Map<number, Comment>()
  const lineOf = (pos: number) => file.getLineAndCharacterOfPosition(pos).line
  const starts = file.getLineStarts()
  const lineEnd = (line: number) => (line + 1 < starts.length ? starts[line + 1] : file.text.length)
  const collect = (ranges: ts.CommentRange[] | undefined) => {
    for (const range of ranges ?? []) {
      if (seen.has(range.pos)) continue
      const startLine = lineOf(range.pos)
      const endLine = lineOf(range.end)
      // A comment stands on its own lines when nothing but whitespace shares
      // its first line before it or its last line after it.
      const alone = file.text.slice(starts[startLine], range.pos).trim() === ''
        && file.text.slice(range.end, lineEnd(endLine)).trim() === ''
      seen.set(range.pos, { text: file.text.slice(range.pos, range.end), startLine, endLine, alone })
    }
  }
  // Every token is visited, punctuation included, so a comment after a `,` or a
  // `}` is read from that token's edge. Trivia ranges scanned from an edge also
  // read into JSX text, where a `//` is text, so ranges that lie inside a JSX
  // text node are dropped. A JSDoc node lies inside its own comment, so it is not
  // scanned.
  const jsxText: [number, number][] = []
  const visit = (node: ts.Node) => {
    if (node.kind >= ts.SyntaxKind.FirstJSDocNode && node.kind <= ts.SyntaxKind.LastJSDocNode) return
    if (ts.isJsxText(node)) jsxText.push([node.pos, node.end])
    collect(ts.getLeadingCommentRanges(file.text, node.pos))
    collect(ts.getTrailingCommentRanges(file.text, node.end))
    node.getChildren(file).forEach(visit)
  }
  visit(file)
  return [...seen.entries()]
    .filter(([pos]) => !jsxText.some(([start, end]) => pos >= start && pos < end))
    .map(([, comment]) => comment)
    .sort((a, b) => a.startLine - b.startLine)
}

/** The words a comment carries once its delimiters are gone. */
function reasonText(comment: string): string {
  return comment
    .replace(/^\/\/|^\/\*+|\*+\/$/g, '')
    .split('\n')
    .map((line) => line.replace(/^\s*\*?/, '').trim())
    .join(' ')
    .trim()
}

/** True when the words left after markers and punctuation are dropped still
 *  make a reason. */
function isReason(text: string): boolean {
  const words = text.replace(MARKERS, ' ').match(/[a-z]{2,}/gi) ?? []
  return words.length >= MIN_REASON_WORDS
}

/** The comments that may state why `shuffle: false` is set, one entry per
 *  place: each comment that starts on the option's own line, and the block of comments
 *  ending right above that line. A block counts only comments that stand alone
 *  on their lines. Each entry is judged on its own, so a bare marker in one
 *  place does not cancel a reason in another. A comment further up, above the
 *  statement the option sits in, does not count: it can describe a whole suite
 *  many lines above the option. */
function shuffleReasons(file: ts.SourceFile, comments: Comment[], option: ts.Node): string[] {
  const lineOf = (pos: number) => file.getLineAndCharacterOfPosition(pos).line
  const optionLine = lineOf(option.getStart(file))
  const blockAbove = (line: number): Comment[] => {
    const block: Comment[] = []
    let above = line
    for (let i = comments.length - 1; i >= 0; i--) {
      const c = comments[i]
      if (c.endLine !== above - 1) continue
      if (!c.alone) break
      block.unshift(c)
      above = c.startLine
    }
    return block
  }
  const text = (block: Comment[]) => block.map((c) => reasonText(c.text)).join(' ').trim()
  return [
    ...comments.filter((c) => c.startLine === optionLine).map((c) => reasonText(c.text)),
    text(blockAbove(optionLine)),
  ]
}

/** The value under any `as`, `satisfies`, `!` or parentheses around it. */
function unwrapped(node: ts.Expression): ts.Expression {
  while (ts.isAsExpression(node) || ts.isSatisfiesExpression(node) || ts.isNonNullExpression(node)
    || ts.isParenthesizedExpression(node) || ts.isTypeAssertionExpression(node)) node = node.expression
  return node
}

/** The value an expression starts with: unwrapped, and on the left of a binary
 *  operator (`&&`, `??`, ...) or before the `?` of a conditional. */
function leadingValue(node: ts.Expression): ts.Expression {
  for (;;) {
    node = unwrapped(node)
    if (ts.isBinaryExpression(node)) node = node.left
    else if (ts.isConditionalExpression(node)) node = node.condition
    else return node
  }
}

/** `<line>: <why>` for every order declaration in one file's source. */
function orderDependence(src: string, fileName = 'scanned.tsx'): string[] {
  const out: string[] = []
  src.split('\n').forEach((line, i) => {
    if (ORDER_DECLARATIONS.some((re) => re.test(line))) out.push(`${i + 1}: declares an order between cases`)
  })
  if (!src.includes('shuffle')) return out
  const kind = fileName.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const file = ts.createSourceFile(fileName, src, ts.ScriptTarget.Latest, true, kind)
  const comments = commentsOf(file)
  const visit = (node: ts.Node) => {
    if (ts.isPropertyAssignment(node) && node.name.getText(file) === 'shuffle'
      && leadingValue(node.initializer).kind === ts.SyntaxKind.FalseKeyword) {
      if (!shuffleReasons(file, comments, node).some(isReason)) {
        out.push(`${file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1}: shuffle: false with no reason beside it`)
      }
    }
    node.forEachChild(visit)
  }
  visit(file)
  return out.sort((a, b) => parseInt(a, 10) - parseInt(b, 10))
}

// One row per case of the two questions the guard asks of a comment: is it
// attached to the `shuffle: false`, and does its text give a reason.
const OFF = "describe('x', { shuffle: false }, () => {})"
const REASON = "the second case reads the first case's spy"
const flagged = (line: number): string[] => [`${line}: shuffle: false with no reason beside it`]
const ROWS = [
  ['attached: an own-line // directly above', `// ${REASON}\n${OFF}`, []],
  ['attached: an own-line block comment directly above', `/* ${REASON} */\n${OFF}`, []],
  ['attached: a JSDoc block directly above', `/**\n * Not shuffled: ${REASON}.\n */\n${OFF}`, []],
  ['attached: a trailing comment on the shuffle: false line', `describe('x', { shuffle: false }, () => { // ${REASON}`, []],
  ['not attached: a trailing comment after code on the line above', `const setup = true // ${REASON}\n${OFF}`, flagged(2)],
  ['not attached: a block comment above followed by code on its line', `/* ${REASON} */ const setup = true\n${OFF}`, flagged(2)],
  ['not attached: a blank line between', `// ${REASON}\n\n${OFF}`, flagged(3)],
  ['not attached: a line of code between', `// ${REASON}\nconst a = 1\n${OFF}`, flagged(3)],
  ['not a comment: // inside a string', `const s = '// ${REASON}'\n${OFF}`, flagged(2)],
  ['not a comment: // inside a URL string', `const u = 'https://example.com/a'\n${OFF}`, flagged(2)],
  ['not a comment: /* */ inside a template', `const t = \`/* ${REASON} */\`\n${OFF}`, flagged(2)],
  ['attached: an own-line comment inside the options object above the option', `describe('x', {\n  // ${REASON}\n  shuffle: false,\n}, () => {})`, []],
  ['reason: plain prose', `// ${REASON}\n${OFF}`, []],
  ['reason: a bare marker above and a reason on the option line', `// TODO\ndescribe('x', { shuffle: false }, () => {}) // ${REASON}`, []],
  ['not a comment: // in JSX text on the option line', `describe('x', { shuffle: false, el: <p>// ${REASON}</p> }, () => {})`, flagged(1)],
  ['value: shuffle: false as const with no comment', "describe('x', { shuffle: false as const }, () => {})", flagged(1)],
  ['value: shuffle: (false) with no comment', "describe('x', { shuffle: (false) }, () => {})", flagged(1)],
  ['value: shuffle: false satisfies boolean with no comment', "describe('x', { shuffle: false satisfies boolean }, () => {})", flagged(1)],
  ['value: shuffle: false! with no comment', "describe('x', { shuffle: false! }, () => {})", flagged(1)],
  ['value: shuffle: false && x with no comment', "describe('x', { shuffle: false && x }, () => {})", flagged(1)],
  ['value: shuffle: false ?? x with no comment', "describe('x', { shuffle: false ?? x }, () => {})", flagged(1)],
  ['value: shuffle: false ? a : b with no comment', "describe('x', { shuffle: false ? a : b }, () => {})", flagged(1)],
  ['attached: a comment after the comma on the option line', `describe('x', {\n  shuffle: false, // ${REASON}\n}, () => {})`, []],
  ['attached: a comment after a closing brace on the option line', `describe('x', { shuffle: false } // ${REASON}\n, () => {})`, []],
  ['attached: a comment after a closing parenthesis and a comma', `describe('x', {\n  shuffle: (false), // ${REASON}\n}, () => {})`, []],
  ['reason: a marker followed by prose', `// TODO: keep unshuffled because ${REASON}\n${OFF}`, []],
  ['no reason: an empty //', `//\n${OFF}`, flagged(2)],
  ['no reason: an empty block comment', `/* */\n${OFF}`, flagged(2)],
  ['no reason: a bare marker', `// TODO\n${OFF}`, flagged(2)],
  ['no reason: a marker in brackets', `// (TODO)\n${OFF}`, flagged(2)],
  ['no reason: a decorated marker', `// - FIXME! XXX...\n${OFF}`, flagged(2)],
  ['no reason: one short word', `// see\n${OFF}`, flagged(2)],
  ['no reason: two words', `// spy leak\n${OFF}`, flagged(2)],
  ['not attached: a comment above a multi-line describe, option lines below it', `// Shared options for the suite below.\ndescribe('x', {\n  timeout: 1000,\n  retry: 0,\n  concurrent: false,\n  shuffle: false,\n}, () => {})`, flagged(6)],
  ['not attached: a comment above an outer describe with an expression body', `// Outer suite covers the widget table.\ndescribe('outer', () =>\n  describe('inner', {\n    a: 1,\n    b: 2,\n    c: 3,\n    shuffle: false,\n  }, () => {}))`, flagged(7)],
  ['not an option: shuffle: false in a type literal', 'type Options = { shuffle: false }', []],
  ['not an option: shuffle: false inside a string', "const note = 'shuffle: false'", []],
] as const

/** The guard as it stood before it read the TypeScript tree: a line naming
 *  `shuffle: false` with no comment-like text in its own line or the three above.
 *  Kept frozen so the self-test below can prove the tree-based guard never
 *  accepts a line this one flagged. */
function lineGuardFlags(src: string): Set<number> {
  const lines = src.split('\n')
  const flags = new Set<number>()
  lines.forEach((line, i) => {
    if (!/\bshuffle\s*:\s*false\b/.test(line)) return
    const window = lines.slice(Math.max(0, i - 3), i + 1)
    if (!window.some((l) => /\/\/|\/\*|^\s*\*/.test(l))) flags.add(i + 1)
  })
  return flags
}

/** Lines naming `shuffle: false` with a reason a reader sees without the
 *  TypeScript tree: a `//` or `/*` on the line outside quotes and before any `<`
 *  (which may open JSX), or comment-only lines directly above it. Read line by
 *  line, independent of the tree-based guard, so the self-test below can prove
 *  that guard keeps accepting them. */
function lineReasonLines(src: string): Set<number> {
  const lines = src.split('\n')
  const commentOnly = (line: string) => /^\s*\/\//.test(line)
    || (/^\s*(?:\/\*|\*)/.test(line) && !/\*\/\s*\S/.test(line))
  const evenQuotes = (text: string) => ['\'', '"', '`'].every((q) => text.split(q).length % 2 === 1)
  const commentOnLine = (line: string): string => {
    for (const match of line.matchAll(/\/\/|\/\*/g)) {
      const before = line.slice(0, match.index)
      if (before.includes('<')) return ''
      if (evenQuotes(before)) return line.slice(match.index)
    }
    return ''
  }
  const reasons = new Set<number>()
  lines.forEach((line, i) => {
    if (!/\bshuffle\s*:\s*false\b/.test(line)) return
    let top = i
    while (top > 0 && commentOnly(lines[top - 1])) top--
    if (isReason(commentOnLine(line)) || isReason(lines.slice(top, i).join(' '))) reasons.add(i + 1)
  })
  return reasons
}

/** Lines the tree-based guard flags as an unexplained `shuffle: false`. */
function shuffleFlags(src: string, fileName?: string): Set<number> {
  return new Set(orderDependence(src, fileName)
    .filter((hit) => hit.endsWith('shuffle: false with no reason beside it'))
    .map((hit) => parseInt(hit, 10)))
}

/** Rows where the line guard flagged text that sets no option. */
const NOT_AN_OPTION_ROWS: ReadonlySet<string> = new Set([
  'not an option: shuffle: false in a type literal',
  'not an option: shuffle: false inside a string',
])

describe('test files do not depend on the order of their cases', () => {
  it('flags order declarations and an unexplained shuffle: false, and passes the fixed shapes', () => {
    expect(orderDependence("  // Cases above must run first; the cache is module-scoped for the file.")).toEqual(['1: declares an order between cases'])
    expect(orderDependence(" * so it must stay LAST in this file.")).toEqual(['1: declares an order between cases'])
    expect(orderDependence("  it('cancels late timers (MUST BE LAST)', async () => {")).toEqual(['1: declares an order between cases'])
    expect(orderDependence("const a = 1\ndescribe('x', { shuffle: false }, () => {")).toEqual(['2: shuffle: false with no reason beside it'])
    expect(orderDependence("// Not shuffled: the second case reads what the first leaves.\ndescribe('x', { shuffle: false }, () => {")).toEqual([])
    expect(orderDependence("describe('x', { shuffle: false }, () => { // the second case reads the first's spy")).toEqual([])
    expect(orderDependence("/**\n * Not shuffled: the second case reads\n * what the first leaves.\n */\ndescribe('x', { shuffle: false }, () => {})")).toEqual([])
  })

  it.each(ROWS)('%s', (_name, src, expected) => {
    expect(orderDependence(src)).toEqual(expected)
  })

  it('reads an order phrase as a declaration only where it names the order of cases', () => {
    expect(orderDependence("// Mocks: must run before importing the component\nexpect(stack[0], 'must stay first').toBe('a')")).toEqual([])
  })

  it.each(ROWS.filter(([name]) => !NOT_AN_OPTION_ROWS.has(name)))('flags every line the line guard flagged: %s', (_name, src) => {
    const missing = [...lineGuardFlags(src)].filter((line) => !shuffleFlags(src).has(line))
    expect(missing).toEqual([])
  })

  it('flags every line the line guard flags anywhere in the website test tree', () => {
    const missing: string[] = []
    for (const root of ROOTS) {
      for (const file of walk(join(WEBSITE, root))) {
        if (file === __filename) continue
        const src = readFileSync(file, 'utf8')
        if (!src.includes('shuffle')) continue
        const flags = shuffleFlags(src, file)
        for (const line of lineGuardFlags(src)) if (!flags.has(line)) missing.push(`${relative(WEBSITE, file)}:${line}`)
      }
    }
    expect(missing).toEqual([])
  })

  it.each(ROWS)('accepts every line the line guard accepted with a real reason beside it: %s', (_name, src) => {
    const lineGuard = lineGuardFlags(src)
    const rejected = [...lineReasonLines(src)].filter((line) => !lineGuard.has(line) && shuffleFlags(src).has(line))
    expect(rejected).toEqual([])
  })

  it('accepts every line the line guard accepts with a real reason beside it anywhere in the website test tree', () => {
    const rejected: string[] = []
    let checked = 0
    for (const root of ROOTS) {
      for (const file of walk(join(WEBSITE, root))) {
        if (file === __filename) continue
        const src = readFileSync(file, 'utf8')
        if (!src.includes('shuffle')) continue
        const lineGuard = lineGuardFlags(src)
        const flags = shuffleFlags(src, file)
        for (const line of lineReasonLines(src)) {
          if (lineGuard.has(line)) continue
          checked++
          if (flags.has(line)) rejected.push(`${relative(WEBSITE, file)}:${line}`)
        }
      }
    }
    // A tree with no explained shuffle: false would pass vacuously.
    expect(checked).toBeGreaterThan(0)
    expect(rejected).toEqual([])
  })

  it('no test file under src or integration declares an order between its cases', () => {
    const offenders: string[] = []
    let scanned = 0
    for (const root of ROOTS) {
      for (const file of walk(join(WEBSITE, root))) {
        if (file === __filename) continue // its fixtures declare an order on purpose
        const rel = relative(WEBSITE, file).split('\\').join('/')
        scanned++
        if (EXEMPT.has(rel)) continue
        for (const hit of orderDependence(readFileSync(file, 'utf8'), file)) offenders.push(`${rel}:${hit}`)
      }
    }
    // A walk that found nothing would pass vacuously.
    expect(scanned).toBeGreaterThan(1000)
    expect(offenders, 'give each case the state it needs, or move the case that changes it to its own file').toEqual([])
  })
})
