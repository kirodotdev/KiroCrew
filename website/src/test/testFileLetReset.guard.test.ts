import { describe, it, expect } from 'vitest'
import { readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import ts from 'typescript'
import { readSource } from './readSource'

/**
 * A `let` shared by a test file's tests is reset before each of them.
 *
 * A test file often holds a mutable binding that a `vi.mock` factory or a stub
 * reads (`let activeSlot = 'slot-7'`, `let mobile = false`), and a test sets it to
 * reach a case. When nothing puts the value back, every later test in the file
 * runs with it, so the result depends on test order: under `--sequence.shuffle`
 * the test that relies on the initial value fails whenever a writer ran first.
 *
 * The rule, checked on every test file under `src/` and `integration/`: a `let`
 * declared at module scope or directly in a `describe` body, that an `it`/`test`
 * body assigns, needs one of
 *  - an assignment in a `beforeEach`/`afterEach`, or
 *  - every writing test restoring it, in a `finally` block or `onTestFinished`, or
 *  - every test in its scope assigning it, so no test can see another's value.
 *
 * Not covered: a binding assigned only through a helper function (a render
 * helper that sets `qc`), which cannot be told apart statically from a helper
 * every test calls first; and state held in a `const` object or array that tests
 * mutate in place.
 */

const WEBSITE_ROOT = join(__dirname, '..', '..')

const repoRelative = (file: string) => relative(WEBSITE_ROOT, file).replaceAll('\\', '/')

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap(entry => {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) return entry === 'node_modules' ? [] : walk(full)
    return /\.test\.tsx?$/.test(entry) ? [full] : []
  })
}

const TEST_CALLS = new Set(['it', 'test'])
const RESET_HOOKS = new Set(['beforeEach', 'afterEach'])
const RESTORE_CALLS = new Set(['onTestFinished', 'onTestFailed'])

type Callback = ts.ArrowFunction | ts.FunctionExpression

/** `it`, `it.each([...])`, `test.skip` and `describe.each(...)(...)` all resolve to their root name. */
function calleeRoot(call: ts.CallExpression): string | null {
  let callee: ts.Expression = call.expression
  while (ts.isPropertyAccessExpression(callee) || ts.isCallExpression(callee)) callee = callee.expression
  return ts.isIdentifier(callee) ? callee.text : null
}

/** The name of the call a callback is passed to, or null when it is not a call argument. */
function callbackOf(node: ts.Node): string | null {
  if (!(ts.isArrowFunction(node) || ts.isFunctionExpression(node))) return null
  return node.parent && ts.isCallExpression(node.parent) ? calleeRoot(node.parent) : null
}

function isDescribeBody(node: ts.Node): node is ts.Block {
  return ts.isBlock(node) && callbackOf(node.parent) === 'describe'
}

/** True when `scope` itself declares `name`, which hides an outer binding of that name. */
function declares(scope: ts.Node, name: string): boolean {
  const bindsName = (binding: ts.BindingName): boolean =>
    ts.isIdentifier(binding)
      ? binding.text === name
      : binding.elements.some(el => !ts.isOmittedExpression(el) && bindsName(el.name))
  if (ts.isFunctionLike(scope)) {
    if (scope.parameters.some(p => bindsName(p.name))) return true
    if (ts.isFunctionExpression(scope) && scope.name?.text === name) return true
  }
  if (ts.isCatchClause(scope) && scope.variableDeclaration && bindsName(scope.variableDeclaration.name)) return true
  if ((ts.isForStatement(scope) || ts.isForOfStatement(scope) || ts.isForInStatement(scope)) &&
      scope.initializer && ts.isVariableDeclarationList(scope.initializer)) {
    if (scope.initializer.declarations.some(d => bindsName(d.name))) return true
  }
  const statements = ts.isBlock(scope) || ts.isSourceFile(scope) || ts.isModuleBlock(scope) ? scope.statements : null
  return !!statements?.some(s =>
    (ts.isVariableStatement(s) && s.declarationList.declarations.some(d => bindsName(d.name))) ||
    ((ts.isFunctionDeclaration(s) || ts.isClassDeclaration(s)) && s.name?.text === name))
}

type Write = { test: Callback | null; inResetHook: boolean; inHelper: boolean; restores: boolean }

/** Where an assignment sits: which test it belongs to, and whether it resets or restores. */
function classifyWrite(node: ts.Node, scope: ts.Node): Write {
  let inHelper = false
  let restores = false
  for (let p = node.parent; p && p !== scope; p = p.parent) {
    if (p.parent && ts.isTryStatement(p.parent) && p.parent.finallyBlock === p) restores = true
    const call = callbackOf(p)
    if (call && RESTORE_CALLS.has(call)) restores = true
    if (call && TEST_CALLS.has(call)) return { test: p as Callback, inResetHook: false, inHelper: false, restores }
    if (call && RESET_HOOKS.has(call)) return { test: null, inResetHook: true, inHelper, restores }
    if (ts.isFunctionLike(p) && !call) inHelper = true
  }
  return { test: null, inResetHook: false, inHelper: true, restores }
}

/** Every `let` binding that a test can leave changed for the next test in its scope. */
function unresetTestLets(source: string, fileName = 'probe.test.ts'): string[] {
  const kind = fileName.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const sf = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true, kind)
  const bindings: Array<{ name: string; scope: ts.SourceFile | ts.Block; line: number }> = []
  const collectLets = (scope: ts.SourceFile | ts.Block) => {
    for (const s of scope.statements) {
      if (!ts.isVariableStatement(s) || !(s.declarationList.flags & ts.NodeFlags.Let)) continue
      for (const d of s.declarationList.declarations) {
        if (ts.isIdentifier(d.name)) {
          bindings.push({ name: d.name.text, scope, line: sf.getLineAndCharacterOfPosition(d.getStart()).line + 1 })
        }
      }
    }
  }
  collectLets(sf)
  const findDescribes = (node: ts.Node) => {
    if (isDescribeBody(node)) collectLets(node)
    ts.forEachChild(node, findDescribes)
  }
  findDescribes(sf)

  const found: string[] = []
  for (const { name, scope, line } of bindings) {
    const writes: Write[] = []
    const tests: Callback[] = []
    const visit = (node: ts.Node) => {
      if (callbackOf(node) && TEST_CALLS.has(callbackOf(node)!)) tests.push(node as Callback)
      if (node !== scope && declares(node, name)) return
      const target =
        ts.isBinaryExpression(node) && node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
          node.operatorToken.kind <= ts.SyntaxKind.LastAssignment ? node.left
          : (ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node)) &&
            (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken) ? node.operand
            : null
      if (target && ts.isIdentifier(target) && target.text === name) writes.push(classifyWrite(node, scope))
      ts.forEachChild(node, visit)
    }
    ts.forEachChild(scope, visit)

    if (writes.some(w => w.inResetHook)) continue
    // A binding a helper writes is out of scope (see the header).
    if (writes.some(w => w.inHelper)) continue
    const writers = new Set(writes.flatMap(w => (w.test ? [w.test] : [])))
    if (writers.size === 0) continue
    const leavesValue = [...writers].some(t => !writes.some(w => w.test === t && w.restores))
    const someTestNeverWrites = tests.some(t => !writers.has(t))
    if (leavesValue && someTestNeverWrites) found.push(`${fileName}:${line} let ${name}`)
  }
  return found
}

describe('test-file lets are reset between tests', () => {
  it('flags a test-written let that no hook resets (positive control)', () => {
    const leaky = `
      let activeSlot: string | undefined = 'slot-7'
      vi.mock('../store', () => ({ store: { getState: () => ({ chat: { activeSlot } }) } }))
      describe('dispatch', () => {
        it('reads the default', () => { expect(read()).toBe('slot-7') })
        it('switches slot', () => { activeSlot = 'incognito-3' })
      })`
    expect(unresetTestLets(leaky)).toEqual(['probe.test.ts:2 let activeSlot'])

    const describeScoped = `
      describe('d', () => {
        let mobile = false
        it('a', () => { mobile = true })
        it.each([1, 2])('b %s', () => { render() })
      })`
    expect(unresetTestLets(describeScoped)).toEqual(['probe.test.ts:3 let mobile'])
  })

  it('accepts a reset hook, a restore, every test writing, and a shadowing local', () => {
    const resetInHook = `
      let mobile = false
      beforeEach(() => { mobile = false })
      it('a', () => { mobile = true })
      it('b', () => { render() })`
    const restoredInFinally = `
      let mobile = false
      it('a', () => { mobile = true; try { render() } finally { mobile = false } })
      it('b', () => { mobile = true; onTestFinished(() => { mobile = false }) })
      it('c', () => { render() })`
    const everyTestWrites = `
      let current = 0
      it('a', () => { current = 1 })
      it('b', () => { current = 2 })`
    const shadowed = `
      let mobile = false
      it('a', () => { let mobile = true; mobile = false })
      it('b', () => { render() })`
    const helperWritten = `
      let qc
      function renderPage() { qc = new QueryClient() }
      it('a', () => { renderPage() })
      it('b', () => { renderPage() })`
    for (const source of [resetInHook, restoredInFinally, everyTestWrites, shadowed, helperWritten]) {
      expect(unresetTestLets(source)).toEqual([])
    }
  })

  it('no test file leaves a let changed for the tests after it', () => {
    const files = [...walk(join(WEBSITE_ROOT, 'src')), ...walk(join(WEBSITE_ROOT, 'integration'))]
    expect(files.length).toBeGreaterThan(1000)
    const offenders = files.flatMap(file => {
      const source = readSource(file)
      return /\blet\s/.test(source) ? unresetTestLets(source, repoRelative(file)) : []
    })
    expect(
      offenders,
      'Reset each of these in a beforeEach (or restore it in a finally / onTestFinished in every test that sets it):\n'
        + offenders.join('\n'),
    ).toEqual([])
  }, 120_000)
})
