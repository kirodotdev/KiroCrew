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
 * shuffling off with `shuffle: false` without a comment saying why. A file that
 * tests what one case leaves for the next (vitestSpyRestore.test.ts) keeps
 * `shuffle: false` with its reason next to it.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'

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

const SHUFFLE_OFF = /\bshuffle\s*:\s*false\b/
const COMMENT = /\/\/|\/\*|^\s*\*/
/** Lines above a `shuffle: false` that may hold its reason. */
const REASON_WINDOW = 3

function* walk(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules') continue
    const p = join(dir, name)
    if (statSync(p).isDirectory()) { yield* walk(p); continue }
    if (/\.test\.tsx?$/.test(name)) yield p
  }
}

/** `<line>: <why>` for every order declaration in one file's source. */
function orderDependence(src: string): string[] {
  const lines = src.split('\n')
  const out: string[] = []
  lines.forEach((line, i) => {
    if (ORDER_DECLARATIONS.some((re) => re.test(line))) out.push(`${i + 1}: declares an order between cases`)
    if (SHUFFLE_OFF.test(line)) {
      const window = lines.slice(Math.max(0, i - REASON_WINDOW), i + 1)
      if (!window.some((l) => COMMENT.test(l))) out.push(`${i + 1}: shuffle: false with no reason beside it`)
    }
  })
  return out
}

describe('test files do not depend on the order of their cases', () => {
  it('flags order declarations and an unexplained shuffle: false, and passes the fixed shapes', () => {
    expect(orderDependence("  // Cases above must run first; the cache is module-scoped for the file.")).toEqual(['1: declares an order between cases'])
    expect(orderDependence(" * so it must stay LAST in this file.")).toEqual(['1: declares an order between cases'])
    expect(orderDependence("  it('cancels late timers (MUST BE LAST)', async () => {")).toEqual(['1: declares an order between cases'])
    expect(orderDependence("const a = 1\ndescribe('x', { shuffle: false }, () => {")).toEqual(['2: shuffle: false with no reason beside it'])
    expect(orderDependence("// Not shuffled: the second case reads what the first leaves.\ndescribe('x', { shuffle: false }, () => {")).toEqual([])
    expect(orderDependence("describe('x', { shuffle: false }, () => { // the second case reads the first's spy")).toEqual([])
    expect(orderDependence("// Mocks: must run before importing the component\nexpect(stack[0], 'must stay first').toBe('a')")).toEqual([])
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
        for (const hit of orderDependence(readFileSync(file, 'utf8'))) offenders.push(`${rel}:${hit}`)
      }
    }
    // A walk that found nothing would pass vacuously.
    expect(scanned).toBeGreaterThan(1000)
    expect(offenders, 'give each case the state it needs, or move the case that changes it to its own file').toEqual([])
  })
})
