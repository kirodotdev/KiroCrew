/**
 * Module-level mutable state in `src/` has a reset registered with `moduleStateReset`.
 *
 * A module-level `let` the module reassigns, a `Map` or `Set` it fills, or an array it
 * pushes to lives as long as the test file, so a test that changes it hands the change
 * to the next test. A file passes when it calls `registerModuleStateReset` or
 * `registerModuleLoadStateReset` (the reset it registers is trusted to cover its
 * state), when `RESET_REGISTERED_ELSEWHERE` names
 * the file that registers its reset, or when the binding is in
 * `moduleStateCacheBaseline.json`. The baseline holds the bindings that predate this
 * guard. SHRINK-ONLY: a listed binding that is gone or now covered must leave it, and
 * a new binding is never added to it; register a reset instead.
 * shortcut: a file that registers any reset counts as covering every binding in it,
 * and a binding is matched by name without scope analysis. Check per binding if a
 * covered file is found to leak.
 */
import { describe, expect, it } from 'vitest'
import { readdirSync } from 'node:fs'
import { join, relative, resolve, sep } from 'node:path'
import ts from 'typescript'

import { readSource } from '../test/readSource'
import baseline from './moduleStateCacheBaseline.json'

const SRC = resolve(__dirname, '..')

/** Files whose state another file resets, with the file that registers that reset. */
const RESET_REGISTERED_ELSEWHERE: ReadonlyMap<string, string> = new Map([
  ['surfaces/registry.ts', 'surfaces/builtins.tsx puts back the surfaces it registered at load'],
])

const REGISTRARS = new Set(['registerModuleStateReset', 'registerModuleLoadStateReset'])

const MUTATING_METHODS: Record<string, ReadonlySet<string>> = {
  Map: new Set(['set', 'delete', 'clear']),
  Set: new Set(['add', 'delete', 'clear']),
  array: new Set(['push', 'pop', 'shift', 'unshift', 'splice', 'sort', 'reverse', 'fill']),
}

const ASSIGNMENTS = new Set([
  ts.SyntaxKind.EqualsToken, ts.SyntaxKind.PlusEqualsToken, ts.SyntaxKind.MinusEqualsToken,
  ts.SyntaxKind.AsteriskEqualsToken, ts.SyntaxKind.BarBarEqualsToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken, ts.SyntaxKind.QuestionQuestionEqualsToken,
])

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === 'test' ? [] : sourceFiles(path)
    return /\.tsx?$/.test(entry.name) && !/\.(test|stories|d)\.tsx?$/.test(entry.name) ? [path] : []
  })
}

function containerKind(init: ts.Expression | undefined): string | null {
  if (!init) return null
  if (ts.isNewExpression(init) && ts.isIdentifier(init.expression)
    && (init.expression.text === 'Map' || init.expression.text === 'Set')) return init.expression.text
  return ts.isArrayLiteralExpression(init) ? 'array' : null
}

/** Module-level bindings `source` changes after load, and whether it registers a reset. */
function moduleState(fileName: string, source: string): { bindings: string[]; registersReset: boolean } {
  const file = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, false)
  const lets = new Set<string>()
  const containers = new Map<string, string>()
  for (const statement of file.statements) {
    if (!ts.isVariableStatement(statement)) continue
    const isLet = (statement.declarationList.flags & ts.NodeFlags.Let) !== 0
    for (const declaration of statement.declarationList.declarations) {
      if (!ts.isIdentifier(declaration.name)) continue
      const kind = containerKind(declaration.initializer)
      if (isLet) lets.add(declaration.name.text)
      else if (kind) containers.set(declaration.name.text, kind)
    }
  }
  const changed = new Set<string>()
  let registersReset = false
  const target = (node: ts.Expression): ts.Expression =>
    ts.isElementAccessExpression(node) || (ts.isPropertyAccessExpression(node) && node.name.text === 'length')
      ? node.expression : node
  const visit = (node: ts.Node): void => {
    if (ts.isBinaryExpression(node) && ASSIGNMENTS.has(node.operatorToken.kind)) {
      if (ts.isIdentifier(node.left) && lets.has(node.left.text)) changed.add(node.left.text)
      const inner = target(node.left)
      if (inner !== node.left && ts.isIdentifier(inner) && containers.get(inner.text) === 'array') changed.add(inner.text)
    } else if ((ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node))
      && (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken)
      && ts.isIdentifier(node.operand) && lets.has(node.operand.text)) {
      changed.add(node.operand.text)
    } else if (ts.isCallExpression(node)) {
      const callee = node.expression
      if (ts.isIdentifier(callee) && REGISTRARS.has(callee.text)) registersReset = true
      if (ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression)) {
        const kind = containers.get(callee.expression.text)
        if (kind && MUTATING_METHODS[kind].has(callee.name.text)) changed.add(callee.expression.text)
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return { bindings: [...changed].sort(), registersReset }
}

/**
 * Only a file holding a module-level `let`, a `new Map` or `new Set`, or a module-level
 * `const` set to an array literal can hit, and parsing every file under `src/` can
 * outrun the 15 s test timeout on a loaded CI runner, so only those files are parsed.
 * shortcut: a module-level declaration that does not start its line is not seen; every
 * one under src/ starts its line today. Parse every file if that formatting changes.
 */
const MAY_HOLD_MODULE_STATE =
  /^(?:export[ \t]+)?let\b|\bnew\s+(?:Map|Set)\b|^(?:export[ \t]+)?const\s+[\w$]+\s*(?::[^=]*(?:=>[^=]*)*)?=\s*\[/m

// One read per source file and a parse of each file the filter keeps, nothing awaited:
// CPU time that grows with the file count and can exceed vitest's 15 s default on a
// loaded host.
const SCAN_TIMEOUT_MS = 60_000

function uncovered(): string[] {
  return sourceFiles(SRC).flatMap((path) => {
    const name = relative(SRC, path).split(sep).join('/')
    if (name === 'lib/moduleStateReset.ts' || RESET_REGISTERED_ELSEWHERE.has(name)) return []
    const source = readSource(path)
    if (!MAY_HOLD_MODULE_STATE.test(source)) return []
    const { bindings, registersReset } = moduleState(path, source)
    return registersReset ? [] : bindings.map((binding) => `${name}: ${binding}`)
  })
}

describe('module-level mutable state has a registered reset', () => {
  it('reports each binding the module changes, and none it only reads', () => {
    const source = [
      'let count = 0',
      'let fixed = 1',
      'const cache = new Map<string, number>()',
      'const lookup = new Set(["a", "b"])',
      'const queue: string[] = []',
      'const order = [1, 2]',
      'const seen = new Set<string>()',
      'export function bump(key: string) { count++; cache.set(key, count); queue.length = 0; seen.add(key) }',
      'export function read() { return fixed + order[0] + (lookup.has("a") ? 1 : 0) }',
    ].join('\n')
    expect(moduleState('fixture.ts', source)).toEqual({ bindings: ['cache', 'count', 'queue', 'seen'], registersReset: false })
  })

  it('parses every file with a declaration the scan reads, and skips a file with none', () => {
    for (const source of [
      'let count = 0',
      'export let ready = false',
      'const cache = new Map<string, number>()',
      'export const seen = new Set()',
      'const queue: string[] = []',
      'const listeners: Array<(next: number) => void> =\n  []',
    ]) expect(MAY_HOLD_MODULE_STATE.test(source), source).toBe(true)
    expect(MAY_HOLD_MODULE_STATE.test(
      'export const LIMIT = 3\nexport function f(): number {\n  let local = 1\n  return local\n}',
    )).toBe(false)
  })

  it('counts a file that registers a reset as covered', () => {
    const source = [
      'const cache = new Map<string, number>()',
      'export function put(key: string) { cache.set(key, 1) }',
      'registerModuleStateReset(() => cache.clear())',
    ].join('\n')
    expect(moduleState('fixture.ts', source).registersReset).toBe(true)
  })

  it('finds no module state under src/ without a reset, outside the baseline', { timeout: SCAN_TIMEOUT_MS }, () => {
    const found = uncovered()
    // A scan that finds only a few bindings has stopped reaching the tree.
    expect(found.length).toBeGreaterThan(100)
    const listed = new Set<string>(baseline)
    expect(found.filter((binding) => !listed.has(binding))).toEqual([])
    // A listed binding that is gone or now has a reset leaves the baseline.
    expect([...listed].filter((binding) => !found.includes(binding))).toEqual([])
  })

  it('names files that register a reset elsewhere only when they hold module state', () => {
    for (const name of RESET_REGISTERED_ELSEWHERE.keys()) {
      expect(moduleState(name, readSource(join(SRC, name))).bindings.length).toBeGreaterThan(0)
    }
  })
})
