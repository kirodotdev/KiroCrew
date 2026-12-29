/**
 * Source-level ratchet: no new raw `<button>`.
 *
 * website/AGENTS.md: use `<Btn>` / `<SendBtn>` rather than a raw `<button>`.
 * eslint has no rule for it, so this counts the intrinsic `button` JSX elements
 * in every non-test `.tsx` under `src/` (TypeScript AST, so prose and strings do
 * not count) and holds each FILE to its count in the baseline. Two branches
 * that add a button to different files then edit different rows; a shared
 * row would take the same edit twice, merge cleanly and fail on main
 * (testing-conventions.md, "Merge-safe ratchets and counts"). A file over its
 * count, or a new one with any, fails. A file under its count passes; lowering
 * its entry is optional and keeps the room from being spent again.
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

function countsBySourceFile(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.endsWith('.test.tsx') && !p.startsWith('test/'))
    .sort()
  for (const rel of files) {
    const source = readFileSync(join(SRC, rel), 'utf8')
    if (!source.includes('<button')) continue
    const n = rawButtonCount(source, rel)
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('raw <button> ratchet', () => {
  const counts = countsBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a raw <button>', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Use <Btn> / <SendBtn> from src/components/ui.tsx, not a raw <button> (website/AGENTS.md).').toEqual([])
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
