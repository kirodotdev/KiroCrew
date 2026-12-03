/**
 * Headings read from markdown SOURCE text, for the Edit view's outline, where no
 * rendered `h1`-`h6` exist: Pierre's editor builds only the rows on screen.
 *
 * Only ATX headings count (`#` to `######` at the start of a line, at most three
 * spaces in, then a space or the end of the line). Lines inside a fenced code
 * block (``` or ~~~, closed by a fence of the same character at least as long)
 * are skipped, so a `# comment` in a shell block is not a heading. Setext
 * headings (a line underlined with `===` or `---`) are not read: telling one from
 * a thematic break needs the paragraph context a line scan does not have.
 */

export interface SourceHeading {
  /** 1 to 6. */
  level: number
  /** The heading text, trailing `#`s and surrounding spaces removed. */
  text: string
  /** 1-based source line. */
  line: number
}

const ATX = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/
const FENCE = /^ {0,3}(`{3,}|~{3,})/

export function sourceHeadings(source: string): SourceHeading[] {
  const out: SourceHeading[] = []
  let fence: string | null = null
  const lines = source.split(/\r\n|\r|\n/)
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const f = FENCE.exec(line)
    if (fence !== null) {
      if (f && f[1][0] === fence[0] && f[1].length >= fence.length && line.trim() === f[1]) fence = null
      continue
    }
    if (f) { fence = f[1]; continue }
    const m = ATX.exec(line)
    if (!m) continue
    const text = (m[2] ?? '').replace(/[ \t]+#+$/, '').replace(/^#+$/, '').trim()
    if (text) out.push({ level: m[1].length, text, line: i + 1 })
  }
  return out
}

/**
 * The heading path that contains `line`: the nearest heading at or above it,
 * then each enclosing heading of a lower level, outermost first.
 */
export function headingPathAt(headings: readonly SourceHeading[], line: number): SourceHeading[] {
  const path: SourceHeading[] = []
  let level = 7
  for (let i = headings.length - 1; i >= 0; i--) {
    const h = headings[i]
    if (h.line > line || h.level >= level) continue
    path.unshift(h)
    level = h.level
    if (level === 1) break
  }
  return path
}

/** Index of the heading whose section holds `line`, or -1 above the first heading. */
export function headingIndexAt(headings: readonly SourceHeading[], line: number): number {
  let idx = -1
  for (let i = 0; i < headings.length && headings[i].line <= line; i++) idx = i
  return idx
}
