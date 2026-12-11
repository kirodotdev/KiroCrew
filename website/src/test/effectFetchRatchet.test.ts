/**
 * Source-level ratchet: no new fetch-into-state effect.
 *
 * website/AGENTS.md: data fetching is React Query, never `useState` + `useEffect`.
 * The `use-react-query` AI review rule is advisory and eslint does not read this
 * shape, so this counts it in every non-test `.ts` / `.tsx` under `src/` with the
 * TypeScript AST: a `useEffect` / `useLayoutEffect` callback that calls the
 * dashboard client (`api.*`, `api` imported from `api/client`) or `fetch`, and also
 * calls a `setX` setter. Each file is held to its count in the baseline: more
 * fails, fewer fails until the entry is lowered, so the total only shrinks.
 *
 * shortcut: a client reached through another name (a wrapper hook, a re-export) or
 * a setter not named `setX` is not counted; widen `fetchesIntoState` if those appear.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './effectFetch.baseline.json'

const SRC = join(__dirname, '..')
const CLIENT_MODULE = /(^|\/)api\/client$/
const SETTER = /^set[A-Z]/

function clientNames(file: ts.SourceFile, rel: string): Set<string> {
  const names = new Set<string>()
  for (const st of file.statements) {
    if (!ts.isImportDeclaration(st) || !ts.isStringLiteral(st.moduleSpecifier)) continue
    const spec = st.moduleSpecifier.text
    if (!CLIENT_MODULE.test(spec) && !(rel.startsWith('api/') && spec === './client')) continue
    const bindings = st.importClause?.namedBindings
    if (!bindings || !ts.isNamedImports(bindings)) continue
    for (const el of bindings.elements) {
      if ((el.propertyName ?? el.name).text === 'api') names.add(el.name.text)
    }
  }
  return names
}

function effectCallback(node: ts.Node): ts.Node | undefined {
  if (!ts.isCallExpression(node)) return undefined
  const callee = node.expression
  const name = ts.isIdentifier(callee) ? callee.text : ts.isPropertyAccessExpression(callee) ? callee.name.text : ''
  if (name !== 'useEffect' && name !== 'useLayoutEffect') return undefined
  const fn = node.arguments[0]
  return fn && (ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) ? fn : undefined
}

function fetchesIntoState(fn: ts.Node, api: Set<string>): boolean {
  let fetches = false
  let sets = false
  const visit = (n: ts.Node): void => {
    if (ts.isCallExpression(n)) {
      const c = n.expression
      if (ts.isIdentifier(c) && c.text === 'fetch') fetches = true
      if (ts.isPropertyAccessExpression(c) && ts.isIdentifier(c.expression) && api.has(c.expression.text)) fetches = true
      if (ts.isIdentifier(c) && SETTER.test(c.text)) sets = true
    }
    ts.forEachChild(n, visit)
  }
  visit(fn)
  return fetches && sets
}

function fetchEffectCount(source: string, rel = 'module.tsx'): number {
  const kind = rel.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const file = ts.createSourceFile(rel, source, ts.ScriptTarget.Latest, true, kind)
  const api = clientNames(file, rel)
  let n = 0
  const visit = (node: ts.Node): void => {
    const fn = effectCallback(node)
    if (fn && fetchesIntoState(fn, api)) n += 1
    ts.forEachChild(node, visit)
  }
  visit(file)
  return n
}

function countsBySourceFile(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => /\.tsx?$/.test(p) && !/\.test\.tsx?$/.test(p) && !p.startsWith('test/'))
    .sort()
  for (const rel of files) {
    const source = readFileSync(join(SRC, rel), 'utf8')
    if (!source.includes('Effect')) continue
    const n = fetchEffectCount(source, rel)
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('fetch-into-state effect ratchet', () => {
  const counts = countsBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds a useEffect that fetches into state', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} (baseline ${pinned[file] ?? 0})`)
    expect(grown, 'Fetch with React Query (useQuery / useMutation), not useState + useEffect (website/AGENTS.md).').toEqual([])
  })

  it('a file that dropped one lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/effectFetch.baseline.json (delete it at 0).').toEqual([])
  })

  it('counts an effect that fetches into state, not other effects', () => {
    const source = [
      "import { api } from '../api/client'",
      'function A() { useEffect(() => { api.get("/x").then(r => setRows(r)) }, []) }',
      'function B() { useEffect(() => { fetch("/y").then(r => r.json()).then(setData) ; setBusy(true) }, []) }',
      'function C() { useEffect(() => { setOpen(false) }, [id]) }',
      'function D() { useEffect(() => { api.post("/seen") }, []) }',
      'function E() { const q = useQuery({ queryKey: ["x"], queryFn: () => api.get("/x") }) }',
    ].join('\n')
    expect(fetchEffectCount(source)).toBe(2)
  })

  it('ignores an api object that is not the dashboard client', () => {
    const source = [
      'const api = petBridge',
      'function A() { useEffect(() => { api.load().then(p => setPos(p)) }, []) }',
    ].join('\n')
    expect(fetchEffectCount(source)).toBe(0)
  })
})
