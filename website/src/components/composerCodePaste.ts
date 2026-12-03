/* Pasted-code fencing: whether a composer paste is code and, if so, which
   fence tag it gets. Both composer engines call it synchronously inside the
   paste event, so it imports nothing: no highlighter enters the first load,
   and the app-sdk ChatEmbed stays store-free.

   The bar is "clearly code". A miss leaves the paste as plain text; a false
   positive changes what the agent reads, so every rule prefers plain. Every
   pattern is anchored to one line and linear in it. */

const MIN_LINES = 3
const SCAN_LINES = 400
const MIN_CODE_SHARE = 0.6
const MAX_PROSE_SHARE = 0.2

/** VS Code and every Code-OSS editor put `vscode-editor-data` on the
 *  clipboard, a JSON object whose `mode` is the source document's language
 *  id. Only ids listed here produce a tag; each value is a fence tag the
 *  transcript highlighter resolves. */
export const EDITOR_MODE_TAGS: ReadonlyMap<string, string> = new Map([
  ['bat', 'bat'],
  ['c', 'c'],
  ['clojure', 'clojure'],
  ['cpp', 'cpp'],
  ['csharp', 'csharp'],
  ['css', 'css'],
  ['dart', 'dart'],
  ['diff', 'diff'],
  ['dockerfile', 'dockerfile'],
  ['dockercompose', 'yaml'],
  ['elixir', 'elixir'],
  ['erlang', 'erlang'],
  ['go', 'go'],
  ['graphql', 'graphql'],
  ['groovy', 'groovy'],
  ['haskell', 'haskell'],
  ['hcl', 'hcl'],
  ['html', 'html'],
  ['ini', 'ini'],
  ['java', 'java'],
  ['javascript', 'javascript'],
  ['javascriptreact', 'jsx'],
  ['json', 'json'],
  ['jsonc', 'jsonc'],
  ['julia', 'julia'],
  ['kotlin', 'kotlin'],
  ['latex', 'latex'],
  ['less', 'less'],
  ['lua', 'lua'],
  ['makefile', 'makefile'],
  ['objective-c', 'objective-c'],
  ['perl', 'perl'],
  ['php', 'php'],
  ['powershell', 'powershell'],
  ['prisma', 'prisma'],
  ['properties', 'ini'],
  ['proto', 'proto'],
  ['proto3', 'proto'],
  ['python', 'python'],
  ['r', 'r'],
  ['ruby', 'ruby'],
  ['rust', 'rust'],
  ['scala', 'scala'],
  ['scss', 'scss'],
  ['shellscript', 'bash'],
  ['solidity', 'solidity'],
  ['sql', 'sql'],
  ['svelte', 'svelte'],
  ['swift', 'swift'],
  ['terraform', 'terraform'],
  ['toml', 'toml'],
  ['typescript', 'typescript'],
  ['typescriptreact', 'tsx'],
  ['vue', 'vue'],
  ['xml', 'xml'],
  ['yaml', 'yaml'],
  ['zig', 'zig'],
])

const EDITOR_PROSE_MODES = new Set(['markdown', 'mdx'])

/** `{ tag }` for a mapped code mode, `'prose'` for a prose mode, null when the
 *  content decides (absent, malformed, plaintext or unmapped). */
function editorHint(editorData: string): { tag: string } | 'prose' | null {
  if (!editorData) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(editorData)
  } catch {
    return null
  }
  if (typeof parsed !== 'object' || parsed === null) return null
  const { version, mode } = parsed as { version?: unknown; mode?: unknown }
  if (version !== 1 || typeof mode !== 'string') return null
  if (EDITOR_PROSE_MODES.has(mode)) return 'prose'
  const tag = EDITOR_MODE_TAGS.get(mode)
  return tag ? { tag } : null
}

/* A fence line may sit under blockquote markers and list markers at any
   indentation. Reading more lines as fences than CommonMark does only makes
   the detector leave more pastes plain. */
const QUOTE_PREFIX = /^(?:[ \t]*>)*/
const FENCE_OPEN = /^([ \t]*)(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*(`{3,}|~{3,})(.*)$/s
const FENCE_CLOSE = /^([ \t]*)(`{3,}|~{3,})[ \t]*$/
const BARE_LIST_MARKER = /^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]*$/

interface Fence { indent: number; marker: string; length: number }

function quoteSplit(line: string): { depth: number; content: string } {
  const prefix = QUOTE_PREFIX.exec(line)?.[0] ?? ''
  let depth = 0
  for (const ch of prefix) if (ch === '>') depth++
  return { depth, content: line.slice(prefix.length) }
}

/** The fence a line opens, or null. A backtick fence's info string may not
 *  hold a backtick. */
function fenceOpener(content: string): Fence | null {
  const m = FENCE_OPEN.exec(content)
  if (!m) return null
  const [, indent, run, info] = m
  if (run[0] === '`' && info.includes('`')) return null
  return { indent: indent.length, marker: run[0], length: run.length }
}

/** A closer uses the opener's marker with a run at least as long, indented no
 *  more than three columns past the opener. */
function closesFence(content: string, fence: Fence): boolean {
  const m = FENCE_CLOSE.exec(content)
  if (!m) return false
  const [, indent, run] = m
  return run[0] === fence.marker && run.length >= fence.length && indent.length <= fence.indent + 3
}

/** The fence open at the end of `draft`, or null. A fence opened inside a
 *  blockquote ends when the quote does. */
function activeFenceAtEnd(draft: string): (Fence & { depth: number }) | null {
  let open: (Fence & { depth: number }) | null = null
  for (const line of draft.replace(/\r\n?/g, '\n').split('\n')) {
    const { depth, content } = quoteSplit(line)
    if (open) {
      if (depth >= open.depth) {
        if (depth === open.depth && closesFence(content, open)) open = null
        continue
      }
      open = null
    }
    const opener = fenceOpener(content)
    if (opener) open = { ...opener, depth }
  }
  return open
}

/** True when the end of `draft` is inside an open fenced code block. */
export function insideOpenFence(draft: string): boolean {
  return activeFenceAtEnd(draft) !== null
}

const LIST_ITEM = /^(?:[-*+\u2022]|\d{1,3}[.)])[ \t]+\S/
// The Latin marks, the CJK 。！？, the danda ।॥, the Arabic question mark ؟ and the
// Urdu full stop ۔: the sentence ends the Meetings app's transcript splitter uses.
// shortcut: a CJK line has no spaces, so the six-word count below never calls it
// prose; count its characters instead if a CJK prose paste is ever fenced.
const SENTENCE_END = /[.?!。！？।॥؟۔]["')\]」』）]?$/
const LABEL_LINE = /^[A-Z][A-Za-z0-9 ]{0,30}:(?:[ \t]+\S.*)?$/

function isProseLine(trimmed: string): boolean {
  if (LIST_ITEM.test(trimmed) || LABEL_LINE.test(trimmed)) return true
  return SENTENCE_END.test(trimmed) && trimmed.split(/[ \t]+/).length >= 6
}

/* Markdown a code paste does not produce: a link or image, or a table row. */
const MARKDOWN_LINK = /(?<![\w\])])!?\[[^[\]\n]+\]\((?:https?:\/\/|mailto:|\.{0,2}\/|#)[^()\s]*\)/
const TABLE_DELIMITER = /^ {0,3}(?:\|[ \t]*)?:?-+:?[ \t]*\|[-:| \t]*$/

const SHELL_SHEBANG = /^#![ \t]*\/(?:usr\/)?bin\/(?:env[ \t]+)?(?:ba|z)?sh\b/
const JAVA_FRAME = /^[ \t]+at [\w$]+(?:\.[\w$<>]+)+\(.*\)$/
const NODE_FRAME = /^[ \t]+at (?:[\w$.<>[\] ]+ )?\(?(?:file:\/\/|\/|[A-Za-z]:\\|[\w.-]+\/)[^()\s]*:\d+:\d+\)?$/
const DIFF_HUNK = /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/
/* A `! ` draft is a shell command (`terminalCommand` in hooks/useTerminalCommand.ts), not markdown. */
export const TERMINAL_DRAFT = /^\s*!(?:\s|$)/

type FenceReason = 'editor-hint' | 'json' | 'shebang' | 'python-traceback' | 'stack-trace' | 'diff' | 'language'
type PlainReason = 'too-short' | 'terminal-command' | 'inside-fence' | 'line-prefix' | 'has-fence' | 'editor-prose' | 'markdown' | 'not-code'

export type CodePasteDecision =
  | { fence: true; tag: string | null; reason: FenceReason }
  | { fence: false; reason: PlainReason }

/** Formats with an exact signature: JSON, shell scripts, tracebacks, stack
 *  traces, diffs. */
function structural(text: string, lines: string[]): { tag: string | null; reason: FenceReason } | null {
  const trimmed = text.trim()
  if (trimmed[0] === '{' || trimmed[0] === '[') {
    try {
      JSON.parse(trimmed)
      return { tag: 'json', reason: 'json' }
    } catch {
      // Not JSON; the later rules decide.
    }
  }
  const first = (lines.find(line => line.trim() !== '') ?? '').trim()
  if (SHELL_SHEBANG.test(first)) return { tag: 'bash', reason: 'shebang' }
  if (first === 'Traceback (most recent call last):') return { tag: null, reason: 'python-traceback' }
  if (lines.filter(line => JAVA_FRAME.test(line) || NODE_FRAME.test(line)).length >= 2) {
    return { tag: null, reason: 'stack-trace' }
  }
  if (first.startsWith('diff --git ')) return { tag: 'diff', reason: 'diff' }
  if (
    lines.some(line => line.startsWith('--- ')) &&
    lines.some(line => line.startsWith('+++ ')) &&
    lines.some(line => DIFF_HUNK.test(line))
  ) {
    return { tag: 'diff', reason: 'diff' }
  }
  return null
}

/* Languages, scored one at a time. A `unique` anchor is a line only that
   language writes; an ordinary anchor needs a second one; a `weak` anchor is a
   line a sentence can also open with and counts half. A language qualifies
   only when the paste as a whole is also shaped like code for it. */
interface Language {
  tag: string
  unique: RegExp[]
  anchors: RegExp[]
  weak?: RegExp[]
  /** A line ending this language's statements, beyond the shared code ends. */
  end?: RegExp
  comment: RegExp
  /** Anchors of a dialect: any hit turns the tag to `refine.tag`. */
  refine?: { tag: string; anchors: RegExp[] }
}

const CLOSER = /^[)\]}]+(?:[;,][;,)]*)?$/
const CODE_END = /(?:[{};([]|=>)$/
const OPENER_END = /[:{([,]$/
const INDENTED = /^(?: {2,}|\t)\S/

const LANGUAGES: Language[] = [
  {
    tag: 'python',
    unique: [
      // Bounded runs keep a long line from making this match quadratic.
      /^[ \t]*(?:async[ \t]+)?def[ \t]+[A-Za-z_]\w*[ \t]*\(.{0,300}\)[ \t]*(?:->[^:]{1,200})?:[ \t]*(?:#.*)?$/,
      /^[ \t]*class[ \t]+[A-Za-z_]\w*[ \t]*(?:\([^)]*\)[ \t]*)?:[ \t]*$/,
      /^[ \t]*from[ \t]+[\w.]+[ \t]+import[ \t]+[\w*(]/,
    ],
    anchors: [
      /^[ \t]*import[ \t]+[\w.]+(?:[ \t]+as[ \t]+\w+)?(?:[ \t]*,[ \t]*[\w.]+)*[ \t]*$/,
      /^[ \t]*(?:if|elif|while)[ \t]+(?:not[ \t]+)?(?!(?:not|in|is|and|or)\b)[\w.[\]()'"]+(?:(?:[ \t]*(?:==|!=|<=|>=|<|>|%|\+|-|\*|\/)[ \t]*|[ \t]+(?:in|not[ \t]+in|is|and|or)[ \t]+)(?:not[ \t]+)?(?!(?:not|in|is|and|or)\b)[\w.[\]()'"]+)*[ \t]*:[ \t]*$/,
      /^[ \t]*for[ \t]+\w+(?:[ \t]*,[ \t]*\w+)*[ \t]+in[ \t]+[\w.[\]()'",][\w.[\]()'", ]*:[ \t]*$/,
      /^[ \t]*(?:else|try|finally)[ \t]*:[ \t]*$/,
      /^[ \t]*except\b[^:]*:[ \t]*$/,
      /\bself\.\w/,
      /^[ \t]*print\(/,
    ],
    weak: [/^[ \t]*return\b[^;]*$/],
    end: /:$/,
    comment: /^#/,
  },
  {
    tag: 'javascript',
    unique: [
      /^[ \t]*import[ \t][\w$*{},\t ]+[ \t]from[ \t]+['"][^'"]+['"];?[ \t]*$/,
      /\bmodule\.exports\b/,
      /^[ \t]*export[ \t]+(?:default|const|let|function|class|interface|type|async)\b/,
    ],
    anchors: [
      /^[ \t]*(?:const|let|var)[ \t]+[\w$]+[ \t]*(?::[^=]+)?=/,
      /^[ \t]*(?:async[ \t]+)?function\b\*?[ \t]*(?:[\w$]+[ \t]*)?(?:<[^>]*>)?\(.*\)/,
      /\)[ \t]*=>/,
      /=>[ \t]*[{(][ \t]*$/,
      /\brequire\([ \t]*['"]/,
      /\bconsole\.(?:log|error|warn|info|debug)\(/,
      /^[ \t]*import[ \t]+['"][^'"]+['"];?[ \t]*$/,
    ],
    refine: {
      tag: 'typescript',
      anchors: [
        /^[ \t]*(?:export[ \t]+)?interface[ \t]+\w+(?:<[^>]*>)?(?:[ \t]+extends[ \t][^{]+|[ \t]*)\{[ \t]*$/,
        /^[ \t]*(?:export[ \t]+)?type[ \t]+\w+(?:<[^>]*>)?[ \t]*=/,
        /^[ \t]*(?:readonly[ \t]+)?[a-z_$][\w$]*\??[ \t]*:[ \t]*(?:string|number|boolean|unknown|any|void|never|bigint|null|undefined)(?:\[\])?[ \t]*(?:[;,][ \t]*)?$/,
        /\)[ \t]*:[ \t]*(?:string|number|boolean|void|Promise<[^>()]+>)[ \t]*(?:\{|=>)/,
        /\bas[ \t]+const\b/,
      ],
    },
    comment: /^(?:\/\/|\/\*|\*)/,
  },
  {
    // A shell session, from its `$ ` prompt lines; a script is told by its shebang.
    tag: 'bash',
    unique: [],
    anchors: [/^[ \t]*\$[ \t]+\S/],
    end: /(?:\\|;)$/,
    comment: /^#/,
  },
]

function hitLines(lines: string[], patterns: RegExp[]): number {
  let hits = 0
  for (const line of lines) if (patterns.some(re => re.test(line))) hits++
  return hits
}

/** The shares of non-blank lines that read as code for `lang`, and as prose. */
function shape(lines: string[], lang: Language, isAnchor: (line: string) => boolean): { code: number; prose: number } {
  let nonblank = 0
  let code = 0
  let prose = 0
  let prev = ''
  for (const line of lines) {
    const trimmed = line.trim()
    if (!trimmed) continue
    nonblank++
    if (lang.comment.test(trimmed)) {
      code++
    } else {
      if (isProseLine(trimmed)) prose++
      if (
        isAnchor(line) ||
        CODE_END.test(trimmed) ||
        CLOSER.test(trimmed) ||
        lang.end?.test(trimmed) ||
        (INDENTED.test(line) && OPENER_END.test(prev.trim()))
      ) code++
    }
    prev = line
  }
  return { code: code / nonblank, prose: prose / nonblank }
}

function scoreLanguage(lines: string[], lang: Language): { tag: string; hits: number } | null {
  const strong = [...lang.unique, ...lang.anchors, ...(lang.refine?.anchors ?? [])]
  const weak = lang.weak ?? []
  const isStrong = (line: string) => strong.some(re => re.test(line))
  const isWeak = (line: string) => !isStrong(line) && weak.some(re => re.test(line))
  const hits = hitLines(lines, strong) + 0.5 * lines.filter(isWeak).length
  if (hitLines(lines, lang.unique) === 0 && hits < 2) return null
  const { code, prose } = shape(lines, lang, line => isStrong(line) || isWeak(line))
  if (code < MIN_CODE_SHARE || prose > MAX_PROSE_SHARE) return null
  const refine = lang.refine
  return { tag: refine && hitLines(lines, refine.anchors) > 0 ? refine.tag : lang.tag, hits }
}

export interface CodePasteContext {
  /** `clipboardData.getData('vscode-editor-data')`. */
  editorData?: string
  /** The draft text before the insertion point. */
  draftBeforeCaret?: string
}

/** Whether a paste becomes a fenced code block, and the rule that decided.
 *  `text` is the paste as the composer stores it (trailing blank lines
 *  already stripped). */
export function detectCodePaste(text: string, { editorData = '', draftBeforeCaret = '' }: CodePasteContext = {}): CodePasteDecision {
  const normalized = text.replace(/\r\n?/g, '\n')
  const allLines = normalized.split('\n')
  const lines = allLines.slice(0, SCAN_LINES)
  if (lines.filter(line => line.trim() !== '').length < MIN_LINES) return { fence: false, reason: 'too-short' }
  if (TERMINAL_DRAFT.test(draftBeforeCaret)) return { fence: false, reason: 'terminal-command' }
  if (insideOpenFence(draftBeforeCaret)) return { fence: false, reason: 'inside-fence' }
  // A fence after a bare `> ` or list marker would leave that line empty.
  const caretLine = quoteSplit(draftBeforeCaret.slice(draftBeforeCaret.lastIndexOf('\n') + 1))
  if (caretLine.content.trim() === '' ? caretLine.depth > 0 : BARE_LIST_MARKER.test(caretLine.content)) return { fence: false, reason: 'line-prefix' }
  if (allLines.some(line => fenceOpener(quoteSplit(line).content) !== null)) return { fence: false, reason: 'has-fence' }

  const hint = editorHint(editorData)
  if (hint === 'prose') return { fence: false, reason: 'editor-prose' }
  if (hint) return { fence: true, tag: hint.tag, reason: 'editor-hint' }

  if (lines.some(line => MARKDOWN_LINK.test(line) || TABLE_DELIMITER.test(line))) return { fence: false, reason: 'markdown' }

  const exact = structural(normalized, lines)
  if (exact) return { fence: true, ...exact }

  let best: { tag: string; hits: number } | null = null
  for (const lang of LANGUAGES) {
    const scored = scoreLanguage(lines, lang)
    if (scored && (!best || scored.hits > best.hits)) best = scored
  }
  if (best) return { fence: true, tag: best.tag, reason: 'language' }
  return { fence: false, reason: 'not-code' }
}

/** True when the first line of `text` opens a fenced code block. */
export function startsWithFence(text: string): boolean {
  const end = text.indexOf('\n')
  return fenceOpener(end < 0 ? text : text.slice(0, end)) !== null
}

/** `block` with the line breaks that put it on lines of its own between
 *  `before` and `after`. Only the last character of `before` and the first of
 *  `after` are read. */
export function onOwnLines(block: string, before: string, after: string): string {
  const lead = before !== '' && !before.endsWith('\n') ? '\n' : ''
  const trail = after !== '' && !after.startsWith('\n') ? '\n' : ''
  return lead + block + trail
}

/** The paste wrapped in a fenced code block with LF line ends, or null to
 *  paste it as it is. */
export function fenceCodePaste(text: string, context?: CodePasteContext): string | null {
  const decision = detectCodePaste(text, context)
  if (!decision.fence) return null
  const body = text.replace(/\r\n?/g, '\n')
  return `\`\`\`${decision.tag ?? ''}\n${body}${body.endsWith('\n') ? '' : '\n'}\`\`\``
}
