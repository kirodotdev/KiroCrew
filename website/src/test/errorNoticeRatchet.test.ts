/**
 * Source-level ratchet: no new hand-written error line.
 *
 * website/AGENTS.md: errors shown to the user render through `ErrorNotice`, never
 * a hand-written `<div className="text-danger">{err}</div>`. The
 * `errors-use-error-notice` AI review rule is advisory, so this counts that shape
 * in every non-test `.tsx` under `src/` with the TypeScript AST: an element whose
 * `className` string holds `text-danger` and whose only content is one `{…}`
 * whose expression names an error (`err`, `error`, `saveError`, `q.error?.message`).
 * Each file is held to its count in the baseline: more fails, fewer fails until
 * the entry is lowered, so the total only shrinks.
 *
 * shortcut: a className built with `cn()` / a template, or an error wrapped in a
 * call (`String(err)`), is not counted; widen `isHandWrittenError` if those appear.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './errorNotice.baseline.json'

const SRC = join(__dirname, '..')
const ERROR_NAME = /err/i

function classNameText(attrs: ts.JsxAttributes): string {
  for (const p of attrs.properties) {
    if (!ts.isJsxAttribute(p) || !ts.isIdentifier(p.name) || p.name.text !== 'className') continue
    const init = p.initializer
    if (init && ts.isStringLiteral(init)) return init.text
  }
  return ''
}

function isHandWrittenError(node: ts.JsxElement): boolean {
  if (!classNameText(node.openingElement.attributes).split(/\s+/).includes('text-danger')) return false
  const content = node.children.filter(c => !(ts.isJsxText(c) && c.containsOnlyTriviaWhiteSpaces))
  if (content.length !== 1) return false
  const only = content[0]
  if (!ts.isJsxExpression(only) || !only.expression) return false
  const expr = only.expression
  const named = ts.isIdentifier(expr) || ts.isPropertyAccessExpression(expr)
  return named && ERROR_NAME.test(expr.getText())
}

function handWrittenErrorCount(source: string, name = 'module.tsx'): number {
  const file = ts.createSourceFile(name, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let n = 0
  const visit = (node: ts.Node): void => {
    if (ts.isJsxElement(node) && isHandWrittenError(node)) n += 1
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
    if (!source.includes('text-danger')) continue
    const n = handWrittenErrorCount(source, rel)
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('hand-written error line ratchet', () => {
  const counts = countsBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a hand-written error line', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Render the error through <ErrorNotice> (website/AGENTS.md).').toEqual([])
  })

  it('a file that dropped one lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/errorNotice.baseline.json (delete it at 0).').toEqual([])
  })

  it('counts a styled error line, not other danger text', () => {
    const source = [
      'const a = <div className="text-danger">{err}</div>',
      'const b = <p className="text-[12px] text-danger mt-1">{q.error?.message}</p>',
      'const c = <span className="text-danger">{count}</span>',
      'const d = <div className="text-danger">Failed: {err}</div>',
      'const e = <ErrorNotice error={err} />',
    ].join('\n')
    expect(handWrittenErrorCount(source)).toBe(2)
  })
})
