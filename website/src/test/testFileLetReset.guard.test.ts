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
 * body assigns (plainly, compound, `++`/`--`, through an array or object pattern,
 * or as a `for…of` target), needs, for each writing test and each test that
 * reads it, one of
 *  - an assignment in an `afterEach` whose `describe` encloses the writer, or in a
 *    `beforeEach` whose `describe` encloses the reader (a hook in a sibling
 *    `describe` runs for neither), or
 *  - the writer restoring it, in a `finally` block or `onTestFinished`, or
 *  - the reader assigning it with a plain `=` before it reads it or calls
 *    anything, so it never sees another test's value.
 * A writer that reads the value first (`count++`, `expect(mobile)…` then
 * `mobile = true`) is a reader of every other writer's value, and of its own
 * when it runs more than once (`it.each`, inside a `describe.each`, or with a
 * `repeats` or `retry` option on the test or an enclosing `describe`). A write
 * in a `beforeAll`/`afterAll` runs once per `describe`, so it resets nothing.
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
const ONCE_HOOKS = new Set(['beforeAll', 'afterAll'])
const RESTORE_CALLS = new Set(['onTestFinished', 'onTestFailed'])
const REPEATING_MODIFIERS = new Set(['each', 'for'])
const RUN_AGAIN_OPTIONS = new Set(['repeats', 'retry'])
const RETRY_COUNT = new Set(['count'])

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

/**
 * The `describe` bodies around `node`, innermost first, ending with the binding's
 * own scope. A hook registered in one of them runs for every test inside it and
 * for no other test.
 */
function enclosingDescribes(node: ts.Node, scope: ts.Node): ts.Node[] {
  const chain: ts.Node[] = []
  for (let p = node.parent; p && p !== scope; p = p.parent) if (isDescribeBody(p)) chain.push(p)
  return [...chain, scope]
}

type ResetHook = { kind: string; describe: ts.Node }
type Write = { test: Callback | null; hook: ResetHook | null; inHelper: boolean; restores: boolean }

/** Where an assignment sits: which test or reset hook it belongs to, and whether it restores. */
function classifyWrite(node: ts.Node, scope: ts.Node): Write {
  let inHelper = false
  let restores = false
  for (let p = node.parent; p && p !== scope; p = p.parent) {
    if (p.parent && ts.isTryStatement(p.parent) && p.parent.finallyBlock === p) restores = true
    const call = callbackOf(p)
    if (call && RESTORE_CALLS.has(call)) restores = true
    if (call && TEST_CALLS.has(call)) return { test: p as Callback, hook: null, inHelper: false, restores }
    if (call && RESET_HOOKS.has(call)) {
      return { test: null, hook: { kind: call, describe: enclosingDescribes(p.parent, scope)[0] }, inHelper, restores }
    }
    // A beforeAll/afterAll runs once for its describe, so its write resets nothing between tests.
    if (call && ONCE_HOOKS.has(call)) return { test: null, hook: null, inHelper, restores }
    if (ts.isFunctionLike(p) && !call) inHelper = true
  }
  return { test: null, hook: null, inHelper: true, restores }
}

function skipOuterExpressions(node: ts.Expression): ts.Expression {
  while (ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node) || ts.isAsExpression(node) ||
         ts.isTypeAssertionExpression(node) || ts.isSatisfiesExpression(node)) node = node.expression
  return node
}

/** The names an assignment target writes: a plain name, or every name in an array or object pattern. */
function assignedNames(target: ts.Expression): string[] {
  const node = skipOuterExpressions(target)
  if (ts.isIdentifier(node)) return [node.text]
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) return assignedNames(node.left)
  if (ts.isSpreadElement(node)) return assignedNames(node.expression)
  if (ts.isArrayLiteralExpression(node)) return node.elements.flatMap(el => (ts.isOmittedExpression(el) ? [] : assignedNames(el)))
  if (ts.isObjectLiteralExpression(node)) {
    return node.properties.flatMap(prop =>
      ts.isShorthandPropertyAssignment(prop) ? [prop.name.text]
        : ts.isPropertyAssignment(prop) ? assignedNames(prop.initializer)
          : ts.isSpreadAssignment(prop) ? assignedNames(prop.expression)
            : [])
  }
  return []
}

/** The target `node` assigns to, when it is an assignment, `++`/`--`, or a `for…of`/`for…in` over an existing binding. */
function writeTarget(node: ts.Node): ts.Expression | null {
  if (ts.isBinaryExpression(node) && node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
      node.operatorToken.kind <= ts.SyntaxKind.LastAssignment) return node.left
  if ((ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node)) &&
      (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken)) return node.operand
  if ((ts.isForOfStatement(node) || ts.isForInStatement(node)) && !ts.isVariableDeclarationList(node.initializer)) {
    return node.initializer
  }
  return null
}

/** True when `node` names the binding `name` (not a property key or member name), outside any scope that shadows it. */
function mentions(node: ts.Node, name: string): boolean {
  if (ts.isIdentifier(node)) {
    const parent = node.parent
    const isMemberName = (ts.isPropertyAccessExpression(parent) && parent.name === node) ||
      ((ts.isPropertyAssignment(parent) || ts.isMethodDeclaration(parent) || ts.isPropertyDeclaration(parent)) &&
        parent.name === node)
    return node.text === name && !isMemberName
  }
  if (declares(node, name)) return false
  return !!ts.forEachChild(node, child => mentions(child, name) || undefined)
}

/** True when evaluating `node` can run other code, such as a mock factory or stub that reads a shared binding. */
function runsCode(node: ts.Node): boolean {
  if (ts.isCallExpression(node) || ts.isNewExpression(node) || ts.isAwaitExpression(node) ||
      ts.isTaggedTemplateExpression(node) || ts.isYieldExpression(node)) return true
  if (ts.isFunctionLike(node)) return false
  return !!ts.forEachChild(node, child => runsCode(child) || undefined)
}

/**
 * True when `test` assigns `name` with a plain `=` before it reads the binding or
 * runs any other statement's code, so it never sees the value an earlier test left. A test
 * that reads first, or writes with `+=`/`++`, or writes only on some path, still
 * reads what the test before it left.
 */
function assignsBeforeReading(test: Callback, name: string): boolean {
  const steps: ts.Node[] = ts.isBlock(test.body) ? [...test.body.statements] : [test.body]
  for (const step of steps) {
    const expression = ts.isExpressionStatement(step) ? skipOuterExpressions(step.expression) : step
    if (ts.isBinaryExpression(expression) && expression.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
        assignedNames(expression.left).includes(name)) {
      // shortcut: a call in the right-hand side (`current = usage(...)`) builds the new value and is taken not to
      // read the binding through a stub; widen this to `runsCode(expression)` if a file is found that does.
      return !mentions(expression.right, name)
    }
    if (mentions(step, name) || runsCode(step)) return false
  }
  return false
}

const keyOf = (prop: ts.ObjectLiteralElementLike) =>
  prop.name && (ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name)) ? prop.name.text : null

/**
 * True when an options object can make a count option above zero: a key in `keys`
 * whose value is not a literal `0`, or anything the guard cannot read (a variable,
 * a spread, a shorthand, a computed key), which counts as above zero.
 */
function setsCount(options: ts.Expression, keys: ReadonlySet<string>, nested?: (value: ts.Expression) => boolean) {
  const node = skipOuterExpressions(options)
  if (!ts.isObjectLiteralExpression(node)) return true
  return node.properties.some(prop => {
    if (ts.isSpreadAssignment(prop) || (prop.name && ts.isComputedPropertyName(prop.name))) return true
    const key = keyOf(prop)
    if (key === null || !keys.has(key)) return false
    if (!ts.isPropertyAssignment(prop)) return true
    const value = skipOuterExpressions(prop.initializer)
    if (ts.isObjectLiteralExpression(value) && nested) return nested(value)
    return !(ts.isNumericLiteral(value) && Number(value.text) === 0)
  })
}

/** True when a test's or describe's options set `repeats`, or `retry` (a number or `{ count }`), above zero. */
const runsAgain = (options: ts.Expression) =>
  setsCount(options, RUN_AGAIN_OPTIONS, retry => setsCount(retry, RETRY_COUNT))

/**
 * True when `test` runs more than once for one binding: an `it.each` row, a test inside a
 * `describe.each` below the binding's scope, or a test whose own options or any enclosing
 * `describe`'s options set `repeats` or `retry`. Those options rerun the tests without
 * running the `describe` body again, so they repeat a test even above the binding's scope.
 */
function repeats(test: Callback, scope: ts.Node): boolean {
  let belowScope = true
  for (let p: ts.Node | undefined = test; p; p = p.parent) {
    if (p === scope) belowScope = false
    const call = callbackOf(p)
    if (!call || !(TEST_CALLS.has(call) || call === 'describe')) continue
    const collector = p.parent as ts.CallExpression
    // vitest 4 reads options only as the second argument, before the callback.
    const options = collector.arguments[1]
    if (options && options !== p && collector.arguments.length >= 3 && runsAgain(options)) return true
    if (!belowScope) continue
    let callee: ts.Expression = collector.expression
    while (ts.isPropertyAccessExpression(callee) || ts.isCallExpression(callee)) {
      if (ts.isPropertyAccessExpression(callee) && REPEATING_MODIFIERS.has(callee.name.text)) return true
      callee = callee.expression
    }
  }
  return false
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
      const target = writeTarget(node)
      if (target && assignedNames(target).includes(name)) writes.push(classifyWrite(node, scope))
      ts.forEachChild(node, visit)
    }
    ts.forEachChild(scope, visit)

    // A binding a helper writes is out of scope (see the header).
    if (writes.some(w => w.inHelper)) continue
    const writers = new Set(writes.flatMap(w => (w.test ? [w.test] : [])))
    if (writers.size === 0) continue
    const resetsAround = (test: Callback, kind: string) => {
      const around = new Set(enclosingDescribes(test, scope))
      return writes.some(w => w.hook?.kind === kind && around.has(w.hook.describe))
    }
    // A writer that assigns first never sees an earlier test's value; one that reads first is a reader too.
    const readsLeftValue = (reader: Callback, writer: Callback) =>
      !(writers.has(reader) && assignsBeforeReading(reader, name)) && (reader !== writer || repeats(reader, scope))
    const leaks = [...writers].some(writer =>
      !writes.some(w => w.test === writer && w.restores) && !resetsAround(writer, 'afterEach') &&
      tests.some(reader => readsLeftValue(reader, writer) && !resetsAround(reader, 'beforeEach')))
    if (leaks) found.push(`${fileName}:${line} let ${name}`)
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

  it('flags a reset hook that runs for neither the writer nor the reader', () => {
    const siblingHook = `
      let mobile = false
      describe('writer', () => { it('a', () => { mobile = true }) })
      describe('reader', () => { it('b', () => { render() }) })
      describe('other', () => {
        beforeEach(() => { mobile = false })
        it('c', () => { render() })
      })`
    expect(unresetTestLets(siblingHook)).toEqual(['probe.test.ts:2 let mobile'])

    const beforeOnlyTheWriter = `
      let mobile = false
      describe('writer', () => {
        beforeEach(() => { mobile = false })
        it('a', () => { mobile = true })
      })
      it('b', () => { render() })`
    expect(unresetTestLets(beforeOnlyTheWriter)).toEqual(['probe.test.ts:2 let mobile'])

    const nestedInDescribeScope = `
      describe('d', () => {
        let mobile = false
        describe('inner', () => {
          afterEach(() => { mobile = false })
          it('a', () => { render() })
        })
        it('b', () => { mobile = true })
        it('c', () => { render() })
      })`
    expect(unresetTestLets(nestedInDescribeScope)).toEqual(['probe.test.ts:3 let mobile'])
  })

  it('flags a let a test writes through an array or object pattern', () => {
    const forms = ['[mobile] = [true]', '[, mobile] = [0, true]', '[...mobile] = [true]', '[[mobile]] = [[true]]',
      '({ mobile } = { mobile: true })', '({ m: mobile } = { m: true })', '({ ...mobile } = {})',
      '(mobile as boolean) = true', 'for (mobile of [true]) render()']
    for (const write of forms) {
      const source = `
        let mobile = false
        it('a', () => { ${write} })
        it('b', () => { render() })`
      expect(unresetTestLets(source), write).toEqual(['probe.test.ts:2 let mobile'])
    }
  })

  const readThenWriteLeaks = [
    { name: 'a writer that reads before it writes', tests: `
        it('a', () => { mobile = true })
        it('b', () => { expect(mobile).toBe(false); mobile = true })` },
    { name: 'a compound write in every test', tests: `
        it('a', () => { mobile += 1 })
        it('b', () => { mobile++ })` },
    { name: 'a writer that runs code before it writes', tests: `
        it('a', () => { mobile = true })
        it('b', () => { render(); mobile = true })` },
    { name: 'a writer that writes only on one path', tests: `
        it('a', () => { mobile = true })
        it('b', () => { if (wide) mobile = true; render() })` },
    { name: 'a writer whose new value reads the old one', tests: `
        it('a', () => { mobile = true })
        it('b', () => { mobile = !mobile })` },
    { name: 'an it.each row that reads the row before it', tests: `
        it.each([1, 2])('a %s', n => { mobile += n })` },
    { name: 'a describe.each below the binding that repeats its writer', tests: `
        describe.each([1, 2])('d %s', n => { it('a', () => { mobile += n }) })` },
    { name: 'a test with repeats', tests: `
        it('a', { repeats: 2 }, () => { mobile++ })` },
    { name: 'a test with retry', tests: `
        it('a', { retry: 2 }, () => { mobile++ })` },
    { name: 'a test with a retry count', tests: `
        test('a', { retry: { count: 1, delay: 10 } }, () => { mobile++ })` },
    { name: 'a describe with repeats', tests: `
        describe('d', { repeats: 1 }, () => { it('a', () => { mobile++ }) })` },
    { name: 'a describe with retry', tests: `
        describe('d', { retry: 3 }, () => { it('a', () => { mobile++ }) })` },
    { name: 'an outer describe with repeats around a nested one', tests: `
        describe('d', { repeats: 1 }, () => { describe('e', () => { it('a', () => { mobile++ }) }) })` },
    { name: 'a chained test with retry', tests: `
        it.concurrent('a', { retry: 1 }, () => { mobile++ })` },
    { name: 'options the guard cannot read', tests: `
        it('a', options, () => { mobile++ })` },
    { name: 'an option under a computed key', tests: `
        it('a', { ['retry']: 2 }, () => { mobile++ })` },
  ]
  it.each(readThenWriteLeaks)('flags a test that reads the value before it writes it: $name', ({ tests }) => {
    expect(unresetTestLets(`
      let mobile = 0
      ${tests}`)).toEqual(['probe.test.ts:2 let mobile'])
  })

  it('flags a describe with repeats or retry around the binding, which its tests share across runs', () => {
    for (const options of ['{ repeats: 2 }', '{ retry: 1 }']) {
      expect(unresetTestLets(`
        describe('d', ${options}, () => {
          let mobile = 0
          it('a', () => { mobile++ })
        })`), options).toEqual(['probe.test.ts:3 let mobile'])
    }
  })

  it('accepts options that never run a test again, and a repeated test that assigns first or is reset', () => {
    const noRerun = ['{ repeats: 0 }', '{ retry: 0, timeout: 5_000 }', '{ retry: { delay: 10 } }',
      '{ retry: { count: 0 } }', '{ timeout: 1_000 }', '{ skip: false }']
    for (const options of noRerun) {
      expect(unresetTestLets(`
        let mobile = 0
        it('a', ${options}, () => { mobile++ })`), options).toEqual([])
    }
    const timeoutAfterTheCallback = `
      let mobile = 0
      it('a', () => { mobile++ }, 5_000)`
    const repeatedButAssignsFirst = `
      let mobile = 0
      it('a', { repeats: 3 }, () => { mobile = 1; mobile++ })`
    const repeatedAndReset = `
      let mobile = 0
      beforeEach(() => { mobile = 0 })
      describe('d', { retry: 2 }, () => { it('a', () => { mobile++ }) })`
    for (const source of [timeoutAfterTheCallback, repeatedButAssignsFirst, repeatedAndReset]) {
      expect(unresetTestLets(source)).toEqual([])
    }
  })

  const onceHookLeaks = [
    { name: 'a beforeAll write', hook: `beforeAll(() => { mobile = false })` },
    { name: 'an afterAll write', hook: `afterAll(() => { mobile = false })` },
    { name: 'a beforeAll write in the describe', hook: `describe('d', () => { beforeAll(() => { mobile = false }) })` },
  ]
  it.each(onceHookLeaks)('still checks a let that a hook running once per describe writes: $name', ({ hook }) => {
    expect(unresetTestLets(`
      let mobile = false
      ${hook}
      it('a', () => { mobile = true })
      it('b', () => { render() })`)).toEqual(['probe.test.ts:2 let mobile'])
  })

  it('accepts a writer that assigns first, a reset reader-writer, a per-row binding, and once-hook-only writes', () => {
    const assignsFirstFromAHelper = `
      let current = usage(null)
      it('a', () => { current = usage({ used: 1 }); mount() })
      it('b', () => { current = usage({ used: 2 }); mount() })`
    const readerWriterResetFirst = `
      let mobile = 0
      beforeEach(() => { mobile = 0 })
      it('a', () => { mobile++ })
      it.each([1, 2])('b %s', n => { expect(mobile).toBe(0); mobile += n })`
    const bindingPerDescribeRow = `
      describe.each([1, 2])('d %s', n => {
        let mobile = 0
        it('a', () => { mobile += n; expect(mobile).toBe(n) })
      })`
    const onlyOnceHooksWrite = `
      let server
      beforeAll(() => { server = start() })
      afterAll(() => { server = undefined })
      it('a', () => { render(server) })`
    const helperInOnceHook = `
      let qc
      beforeAll(() => { setup = () => { qc = new QueryClient() } })
      it('a', () => { qc = null })
      it('b', () => { render() })`
    for (const source of [assignsFirstFromAHelper, readerWriterResetFirst, bindingPerDescribeRow, onlyOnceHooksWrite,
      helperInOnceHook]) {
      expect(unresetTestLets(source)).toEqual([])
    }
  })

  it('accepts a hook whose describe encloses the writer (afterEach) or the reader (beforeEach)', () => {
    const ancestorHook = `
      let mobile = false
      describe('all', () => {
        beforeEach(() => { mobile = false })
        describe('writer', () => { it('a', () => { mobile = true }) })
        describe('reader', () => { it('b', () => { render() }) })
      })`
    const afterTheWriter = `
      let mobile = false
      describe('writer', () => {
        afterEach(() => { [mobile] = [false] })
        it('a', () => { mobile = true })
      })
      it('b', () => { render() })`
    const beforeTheReader = `
      let mobile = false
      it('a', () => { mobile = true })
      describe('reader', () => {
        beforeEach(() => { mobile = false })
        it('b', () => { render() })
      })`
    for (const source of [ancestorHook, afterTheWriter, beforeTheReader]) {
      expect(unresetTestLets(source)).toEqual([])
    }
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
