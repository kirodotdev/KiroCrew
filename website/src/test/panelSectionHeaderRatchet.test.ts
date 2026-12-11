/**
 * Source-level ratchet: no new hand-rolled panel section header.
 *
 * website/AGENTS.md: never hand-roll a panel section header; use
 * `PanelSectionHeader` from `src/components/ui.tsx`. That component is a label
 * followed by one hairline rule (`<span className="flex-1 h-px bg-border" />`), so
 * this counts the same shape in every non-test `.tsx` under `src/` with the
 * TypeScript AST: an element or fragment whose children hold exactly one self-closing rule
 * (`className` with both `flex-1` and `h-px`) and something before it. A divider
 * with a rule on each side (`—— or ——`) is not counted. Each file is held to its
 * count in the baseline: more fails, fewer fails until the entry is lowered.
 *
 * shortcut: a rule whose className is built with `cn()` / a template is not
 * counted; widen `isRule` if those appear.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './panelSectionHeader.baseline.json'

const SRC = join(__dirname, '..')
const DEFINITION = 'components/ui.tsx'

function isRule(node: ts.JsxChild): boolean {
  if (!ts.isJsxSelfClosingElement(node)) return false
  for (const p of node.attributes.properties) {
    if (!ts.isJsxAttribute(p) || !ts.isIdentifier(p.name) || p.name.text !== 'className') continue
    const init = p.initializer
    if (!init || !ts.isStringLiteral(init)) return false
    const tokens = init.text.split(/\s+/)
    return tokens.includes('flex-1') && tokens.includes('h-px')
  }
  return false
}

function isHandRolledHeader(node: ts.JsxElement | ts.JsxFragment): boolean {
  const content = node.children.filter(c => !(ts.isJsxText(c) && c.containsOnlyTriviaWhiteSpaces))
  const rules = content.filter(isRule)
  return rules.length === 1 && content.indexOf(rules[0]) > 0
}

function handRolledHeaderCount(source: string, rel = 'module.tsx'): number {
  const file = ts.createSourceFile(rel, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let n = 0
  const visit = (node: ts.Node): void => {
    if ((ts.isJsxElement(node) || ts.isJsxFragment(node)) && isHandRolledHeader(node)) n += 1
    ts.forEachChild(node, visit)
  }
  visit(file)
  return n
}

function countsBySourceFile(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.endsWith('.test.tsx') && !p.startsWith('test/') && p !== DEFINITION)
    .sort()
  for (const rel of files) {
    const source = readFileSync(join(SRC, rel), 'utf8')
    if (!source.includes('h-px')) continue
    const n = handRolledHeaderCount(source, rel)
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('hand-rolled panel section header ratchet', () => {
  const counts = countsBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a hand-rolled panel section header', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Use <PanelSectionHeader> from src/components/ui.tsx (website/AGENTS.md).').toEqual([])
  })

  it('a file that dropped one lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/panelSectionHeader.baseline.json (delete it at 0).').toEqual([])
  })

  it('counts a label followed by one rule, not a two-sided divider', () => {
    const source = [
      'const a = <div className="flex gap-2"><span>{label}</span><span className="flex-1 h-px bg-border" /></div>',
      'const b = <div><span className="h-px flex-1 bg-border" /><span>or</span><span className="h-px flex-1 bg-border" /></div>',
      'const c = <div><span className="flex-1 h-px bg-border" /><span>{label}</span></div>',
      'const d = <div><span>{label}</span><span className="flex-1" /></div>',
      'const e = <PanelSectionHeader label={label} />',
      'const f = <><span>{name}</span><span className="flex-1 min-w-0 h-px bg-border" /></>',
    ].join('\n')
    expect(handRolledHeaderCount(source)).toBe(2)
  })
})
