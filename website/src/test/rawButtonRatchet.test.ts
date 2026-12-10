/**
 * Source-level ratchet: no new raw `<button>`.
 *
 * website/AGENTS.md: use `<Btn>` / `<SendBtn>` rather than a raw `<button>`.
 * eslint has no rule for it, so this counts the intrinsic `button` JSX elements
 * in every non-test `.tsx` under `src/` (TypeScript AST, so prose and strings do
 * not count) and holds each DIRECTORY to its count in the baseline. A count per
 * directory, not per file, keeps the baseline short and lets a button move
 * between files of one folder. A directory over its count, or a new one with
 * any, fails. A directory under its count also fails until its baseline entry
 * is lowered, so the total only shrinks.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './rawButton.baseline.json'

const SRC = join(__dirname, '..')

function rawButtonCount(source: string, name = 'module.tsx'): number {
  const file = ts.createSourceFile(name, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let n = 0
  const visit = (node: ts.Node): void => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      ts.isIdentifier(node.tagName) &&
      node.tagName.text === 'button'
    ) {
      n += 1
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return n
}

function countsByDirectory(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.endsWith('.test.tsx') && !p.startsWith('test/'))
    .sort()
  for (const rel of files) {
    const source = readFileSync(join(SRC, rel), 'utf8')
    if (!source.includes('<button')) continue
    const n = rawButtonCount(source, rel)
    if (n === 0) continue
    const dir = ['src', ...rel.split('/').slice(0, -1)].join('/')
    counts[dir] = (counts[dir] ?? 0) + n
  }
  return counts
}

describe('raw <button> ratchet', () => {
  const counts = countsByDirectory()
  const pinned = baseline as Record<string, number>

  it('no directory adds a raw <button>', () => {
    const grown = Object.entries(counts)
      .filter(([dir, n]) => n > (pinned[dir] ?? 0))
      .map(([dir, n]) => `${dir}: ${n} (baseline ${pinned[dir] ?? 0})`)
    expect(grown, 'Use <Btn> / <SendBtn> from src/components/ui.tsx, not a raw <button> (website/AGENTS.md).').toEqual([])
  })

  it('a directory that dropped a raw <button> lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([dir, n]) => (counts[dir] ?? 0) < n)
      .map(([dir, n]) => `${dir}: ${counts[dir] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/rawButton.baseline.json (delete it at 0).').toEqual([])
  })

  it('counts button elements, not text that names one', () => {
    const source = [
      'const a = <button onClick={go}>Go</button>',
      'const b = <button type="button" />',
      'const c = <Btn>Ok</Btn>',
      '// never a raw <button>',
      "const d = '<button>'",
    ].join('\n')
    expect(rawButtonCount(source)).toBe(2)
  })
})
