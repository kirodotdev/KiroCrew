/**
 * Source-level ratchet: no new CSS `@keyframes`.
 *
 * website/AGENTS.md: animation is Framer Motion. website/docs/frontend-conventions.md:
 * do not add a new CSS `@keyframes`. The `use-framer-motion` AI review rule is
 * advisory, so this test is the check that fails on a new block.
 *
 * This counts the `@keyframes <name>` definitions in every non-test `.css`,
 * `.ts` and `.tsx` file under `src/` (CSS-in-JS strings included) and holds
 * each file to its count in the baseline. A file over its count, or a new file
 * with any, fails. A file under its count also fails until its baseline entry
 * is lowered, so the total only shrinks. A count per file, not a diff grep,
 * keeps a moved block from reading as a new one.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import baseline from './cssKeyframes.baseline.json'

const SRC = join(__dirname, '..')
const KEYFRAMES = /@keyframes\s+[A-Za-z_][\w-]*/g

function keyframesCount(source: string): number {
  return source.match(KEYFRAMES)?.length ?? 0
}

function countsBySourceFile(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => /\.(css|tsx?)$/.test(p) && !/\.test\.tsx?$/.test(p) && !p.startsWith('test/'))
    .sort()
  for (const rel of files) {
    const n = keyframesCount(readFileSync(join(SRC, rel), 'utf8'))
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('CSS @keyframes ratchet', () => {
  const counts = countsBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a CSS @keyframes', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Animate with Framer Motion instead of a new CSS @keyframes (website/AGENTS.md).').toEqual([])
  })

  it('a file that dropped a @keyframes lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/cssKeyframes.baseline.json (delete it at 0).').toEqual([])
  })

  it('counts named definitions, not prose that mentions the at-rule', () => {
    const source = [
      '@keyframes spin { to { transform: rotate(1turn) } }',
      '`@keyframes kg-bob{0%{opacity:0}}`',
      '/* no new CSS @keyframes. */',
      '// Do NOT add new CSS @keyframes — use Framer Motion',
    ].join('\n')
    expect(keyframesCount(source)).toBe(2)
  })
})
