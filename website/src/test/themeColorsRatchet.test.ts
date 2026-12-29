/**
 * Source-level ratchet: no new raw color literal.
 *
 * website/AGENTS.md: styling uses design tokens (`var(--bg)`, `var(--text)`, …),
 * so no new literal color. `shadcn/no-raw-colors` in eslint covers palette classes and
 * SVG color attributes; `scripts/check-theme-colors.mjs` finds the `#hex` / `rgb()`
 * literals those rules do not read, but only reports. This test runs that script's
 * own scan (`--json`) and holds each file to its count of literal lines in the
 * baseline. A file over its count, or a new file with any, fails. A file under its
 * count also fails until its baseline entry is lowered, so the total only shrinks.
 */
import { describe, it, expect } from 'vitest'
import { spawnSync } from 'node:child_process'
import { join } from 'node:path'
import baseline from './themeColors.baseline.json'

const SCRIPT = join(__dirname, '../../scripts/check-theme-colors.mjs')

function literalLinesByFile(): Record<string, number> {
  const run = spawnSync(process.execPath, [SCRIPT, '--json'], { encoding: 'utf8' })
  expect(run.status, run.stderr).toBe(0)
  return JSON.parse(run.stdout) as Record<string, number>
}

describe('raw color literal ratchet', () => {
  const counts = literalLinesByFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a raw color literal', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Use a theme token such as var(--accent), not a literal color (website/AGENTS.md).').toEqual([])
  })

  it('a file that dropped a literal lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/themeColors.baseline.json (delete it at 0).').toEqual([])
  })
})
