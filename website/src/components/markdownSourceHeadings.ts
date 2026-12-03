/**
 * Source-line heading records and the pure navigation helpers shared by the
 * Edit outline and its worker. Markdown parsing lives only in the worker-side
 * module so importing these helpers cannot pull remark onto the main thread.
 */
export interface SourceHeading {
  /** 1 to 6. */
  level: number
  /** The rendered heading text, with Markdown formatting removed. */
  text: string
  /** 1-based source line. */
  line: number
}

/** The source string itself is the worker request payload. */
export type SourceHeadingsWorkerRequest = string

/** `false` signals module readiness; an array is the completed parse. */
export type SourceHeadingsWorkerResponse = false | SourceHeading[]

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
