/**
 * Source-level ratchet: a mock answer one test sets must not reach the next test.
 *
 * `vi.clearAllMocks()` (and the `restoreMocks: true` config, which only restores
 * `vi.spyOn` spies) clears a `vi.fn()`'s calls but keeps its implementation. So
 * `vi.mocked(api.listInstances).mockResolvedValue(list([]))` in one test is still
 * the answer in the next test that never set one, and that test passes or fails
 * by which test ran before it. `vitest --sequence.shuffle` showed it in
 * `SettingsRemoteCrewPanelCoverage` (four edit cases rendered an empty crew list)
 * and `InstancesViewport` (auto-warm read a down tunnel).
 *
 * A mock answer set inside a test is CARRIED when it can reach another test of
 * the file: no `afterEach` of the setting test and no `beforeEach` of the other
 * test sets, resets or reassigns that mock, and the other test does not set it
 * either. A hook covers the tests of its own `describe` and of the ones inside it.
 * A one-shot answer (`mockResolvedValueOnce` and the other `...Once` setters) is
 * carried the same way, but only a reset clears it: `mockClear()` keeps the
 * queue, and a persistent answer set later still sits behind it. Any of these
 * keeps an answer per test:
 *  - set its answer in `beforeEach` (persistent answers only), or reset it there
 *    with `mockReset()`;
 *  - `vi.resetAllMocks()` in `beforeEach`, with defaults written as
 *    `vi.fn(impl)` (a reset keeps that impl, it drops `.mockResolvedValue()`),
 *    or a `captureMockDefaults()` restorer there;
 *  - a `vi.spyOn` spy, or a `vi.fn()` local to the test.
 *
 * shortcut: the scan sees setters written in the test file only (not ones a
 * shared helper module makes, nor one a helper applies to a mock it is handed
 * as an argument). It also skips a setter on a name the test declares itself
 * (`const { api } = await import(...)`) and on a `vi.spyOn` of a function that
 * is already a mock, and cannot tell a one-shot answer the test itself consumed
 * from one it left queued. Upgrade if a carried answer slips through that way.
 *
 * The baseline freezes the files that carried answers when this ratchet landed.
 * It may only shrink: a fixed entry must be removed, and a new carried answer
 * fails.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './carriedMockAnswers.baseline.json'

const WEBSITE = join(__dirname, '..', '..')
const SETTERS = new Set(['mockResolvedValue', 'mockRejectedValue', 'mockReturnValue', 'mockImplementation'])
const ONCE_SETTERS = new Set(['mockResolvedValueOnce', 'mockRejectedValueOnce', 'mockReturnValueOnce', 'mockImplementationOnce'])
const RESETTERS = new Set(['mockReset', 'mockRestore'])
const TEST_FNS = new Set(['it', 'test'])
const HOOKS = new Set(['beforeEach', 'afterEach'])

function calleeRoot(expr: ts.Expression): string {
  let e: ts.Expression = expr
  while (ts.isCallExpression(e) || ts.isPropertyAccessExpression(e)) e = e.expression
  return ts.isIdentifier(e) ? e.text : ''
}

function unwrap(expr: ts.Expression): ts.Expression {
  let e = expr
  while (ts.isParenthesizedExpression(e) || ts.isAsExpression(e) || ts.isNonNullExpression(e)) e = e.expression
  return e
}

function isViMocked(e: ts.Expression, sf: ts.SourceFile): e is ts.CallExpression {
  return ts.isCallExpression(e) && e.expression.getText(sf) === 'vi.mocked' && e.arguments.length > 0
}

/** Mocks are named by their source text, without `vi.mocked()` or a setter chain. */
function mockName(expr: ts.Expression, sf: ts.SourceFile): string {
  const e = unwrap(expr)
  if (isViMocked(e, sf)) return mockName(e.arguments[0], sf)
  if (ts.isPropertyAccessExpression(e) && isViMocked(unwrap(e.expression), sf)) {
    return `${mockName((unwrap(e.expression) as ts.CallExpression).arguments[0], sf)}.${e.name.text}`
  }
  if (ts.isCallExpression(e) && ts.isPropertyAccessExpression(e.expression) && /^mock[A-Z]/.test(e.expression.name.text)) {
    return mockName(e.expression.expression, sf)
  }
  return e.getText(sf).replace(/\s+/g, ' ')
}

function rootIdentifier(expr: ts.Expression, sf: ts.SourceFile): string | null {
  let e = unwrap(expr)
  for (;;) {
    if (ts.isPropertyAccessExpression(e) || ts.isElementAccessExpression(e)) e = unwrap(e.expression)
    else if (isViMocked(e, sf)) e = unwrap(e.arguments[0])
    else if (ts.isCallExpression(e) && ts.isPropertyAccessExpression(e.expression)) e = unwrap(e.expression.expression)
    else break
  }
  return ts.isIdentifier(e) ? e.text : null
}

/** A `vi.fn()` or `vi.spyOn()` made right there, under any setter chain, is new to the test. */
function isFreshMock(expr: ts.Expression, sf: ts.SourceFile): boolean {
  let e = unwrap(expr)
  while (ts.isCallExpression(e) && ts.isPropertyAccessExpression(e.expression) && /^mock[A-Z]/.test(e.expression.name.text)) {
    e = unwrap(e.expression.expression)
  }
  return ts.isCallExpression(e) && /^vi\.(fn|spyOn)$/.test(e.expression.getText(sf).replace(/\s+/g, ''))
}

/** What `captureMockDefaults(holder)` covers: `api` or `{ ...api, a }` keeps `api.*` and `a`. */
function capturedNames(holder: ts.Expression, sf: ts.SourceFile): { prefixes: string[]; names: string[] } {
  const e = unwrap(holder)
  if (ts.isObjectLiteralExpression(e)) {
    const prefixes: string[] = []
    const names: string[] = []
    for (const prop of e.properties) {
      if (ts.isSpreadAssignment(prop)) prefixes.push(`${mockName(prop.expression, sf)}.`)
      else if (ts.isShorthandPropertyAssignment(prop)) names.push(prop.name.text)
    }
    return { prefixes, names }
  }
  return { prefixes: [`${mockName(e, sf)}.`], names: [] }
}

type Context = 'module' | 'helper' | 'hook' | 'test'

/** What one test, hook or module-level helper does to mocks. */
interface MockWrites {
  /** Persistent answers it sets. */
  sets: Set<string>
  /** One-shot (`...Once`) answers it queues. */
  queues: Set<string>
  /** Mocks it resets (`mockReset`, `mockRestore`) or replaces by assignment. */
  resets: Set<string>
  /** Identifiers it calls: helpers and `captureMockDefaults` restorers. */
  calls: Set<string>
  resetsAll: boolean
}

interface Hook extends MockWrites { scope: number; kind: 'before' | 'after' }
interface TestCase extends MockWrites { scope: number }

/** A function's parameter names: a mock passed in is the caller's to name, not this scan's. */
function paramNames(fn: ts.Node | undefined): Set<string> {
  const names = new Set<string>()
  if (!fn || !(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn) || ts.isFunctionDeclaration(fn))) return names
  const collect = (n: ts.Node) => { if (ts.isIdentifier(n)) names.add(n.text); else ts.forEachChild(n, collect) }
  for (const param of fn.parameters) collect(param.name)
  return names
}

const noWrites = (): MockWrites => ({ sets: new Set(), queues: new Set(), resets: new Set(), calls: new Set(), resetsAll: false })

/** The mocks a test file's tests set that outlive the test, by name. */
export function carriedMockAnswers(source: string, fileName = 'x.test.tsx'): string[] {
  const sf = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true,
    fileName.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  // Lexical describe scopes: a hook applies to the tests of its own scope and of every scope inside it.
  const parentOf: number[] = [-1]
  const hooks: Hook[] = []
  const tests: TestCase[] = []
  const helpers = new Map<string, MockWrites>()
  const restorers = new Map<string, { prefixes: string[]; names: string[] }>()

  function visit(node: ts.Node, ctx: Context, scope: number, writes: MockWrites | null, locals: Set<string>) {
    if (ts.isCallExpression(node)) {
      const fn = calleeRoot(node.expression)
      const body = node.arguments.find(a => ts.isArrowFunction(a) || ts.isFunctionExpression(a))
      if (fn === 'describe' && body && ctx === 'module') {
        parentOf.push(scope)
        const inner = parentOf.length - 1
        ts.forEachChild(node, c => visit(c, ctx, c === body ? inner : scope, writes, locals))
        return
      }
      if (HOOKS.has(fn) && ts.isIdentifier(node.expression)) {
        const hook: Hook = { ...noWrites(), scope, kind: fn === 'beforeEach' ? 'before' : 'after' }
        hooks.push(hook)
        for (const arg of node.arguments) if (ts.isIdentifier(arg)) hook.calls.add(arg.text)
        if (body) visit(body, 'hook', scope, hook, locals)
        return
      }
      if (body && TEST_FNS.has(fn)) {
        const test: TestCase = { ...noWrites(), scope }
        tests.push(test)
        const testLocals = new Set([...locals, ...paramNames(body)])
        ts.forEachChild(node, c => visit(c, c === body ? 'test' : ctx, scope, c === body ? test : writes, testLocals))
        return
      }
      if (ctx !== 'module' && writes && ts.isIdentifier(node.expression)) writes.calls.add(node.expression.text)
      if (ctx !== 'module' && writes && ts.isPropertyAccessExpression(node.expression)) {
        const method = node.expression.name.text
        const receiver = node.expression.expression
        if (node.expression.getText(sf) === 'vi.resetAllMocks') writes.resetsAll = true
        const once = ONCE_SETTERS.has(method)
        if (RESETTERS.has(method)) writes.resets.add(mockName(receiver, sf))
        else if (SETTERS.has(method) || once) {
          const root = rootIdentifier(receiver, sf)
          if (!isFreshMock(receiver, sf) && !(root && locals.has(root))) {
            ;(once ? writes.queues : writes.sets).add(mockName(receiver, sf))
          }
        }
      }
    }
    if (ctx === 'module') {
      const helper = ts.isFunctionDeclaration(node) && node.name ? { name: node.name.text, fn: node, body: node.body }
        : ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
          && (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))
          ? { name: node.name.text, fn: node.initializer, body: node.initializer.body } : null
      if (helper?.body) {
        const helperWrites = noWrites()
        helpers.set(helper.name, helperWrites)
        visit(helper.body, 'helper', scope, helperWrites, paramNames(helper.fn))
        return
      }
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
        && ts.isCallExpression(node.initializer) && calleeRoot(node.initializer.expression) === 'captureMockDefaults'
        && node.initializer.arguments.length) {
        restorers.set(node.name.text, capturedNames(node.initializer.arguments[0], sf))
      }
    }
    if (ctx === 'hook' && writes && ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
      writes.resets.add(node.left.getText(sf))
    }
    if (ctx === 'test' && ts.isVariableDeclaration(node)) {
      const collect = (n: ts.Node) => { if (ts.isIdentifier(n)) locals.add(n.text); else ts.forEachChild(n, collect) }
      collect(node.name)
    }
    if (ctx === 'test' && ts.isFunctionDeclaration(node) && node.name) locals.add(node.name.text)
    ts.forEachChild(node, c => visit(c, ctx, scope, writes, locals))
  }

  visit(sf, 'module', 0, null, new Set())

  // A helper's writes count where it is called. One nobody visibly calls (a callback, a
  // helper of a helper) is charged to a test of its own at the top scope.
  const called = new Set<string>()
  const absorb = (into: MockWrites) => {
    for (const name of into.calls) {
      const helper = helpers.get(name)
      if (!helper) continue
      called.add(name)
      for (const k of ['sets', 'queues', 'resets'] as const) for (const m of helper[k]) into[k].add(m)
      into.resetsAll ||= helper.resetsAll
    }
  }
  hooks.forEach(absorb)
  tests.forEach(absorb)
  for (const [name, helper] of helpers) {
    if (!called.has(name) && (helper.sets.size || helper.queues.size)) tests.push({ ...helper, calls: new Set(), scope: 0 })
  }

  const chain = (scope: number) => { const ids: number[] = []; for (let s = scope; s >= 0; s = parentOf[s]) ids.push(s); return ids }
  const applicable = (scope: number, kind: Hook['kind']) => {
    const ids = new Set(chain(scope))
    return hooks.filter(h => h.kind === kind && ids.has(h.scope))
  }
  const restoredBy = (hook: Hook, name: string) => [...hook.calls].some(fn => {
    const covered = restorers.get(fn)
    return !!covered && (covered.names.includes(name) || covered.prefixes.some(p => name.startsWith(p)))
  })
  // A reset or restore clears a queued one-shot answer; a hook that only sets an answer does not.
  const keeps = (hook: Hook, name: string, once: boolean) =>
    hook.resetsAll || hook.resets.has(name) || restoredBy(hook, name) || (!once && hook.sets.has(name))
  const before = tests.map(t => applicable(t.scope, 'before'))
  const after = tests.map(t => applicable(t.scope, 'after'))
  // The answer `from` leaves is gone before `to` runs when `from`'s afterEach or `to`'s beforeEach clears it.
  const cleared = (from: number, to: number, name: string, once: boolean) =>
    after[from].some(h => keeps(h, name, once)) || before[to].some(h => keeps(h, name, once))

  const carried = new Set<string>()
  tests.forEach((test, i) => {
    for (const name of test.sets) {
      if (tests.some((other, j) => j !== i && !other.sets.has(name) && !cleared(i, j, name, false))) carried.add(name)
    }
    for (const name of test.queues) {
      if (tests.some((_other, j) => j !== i && !cleared(i, j, name, true))) carried.add(name)
    }
  })
  return [...carried].sort()
}

/** A test file's baseline key: `dir/rel` with forward slashes on every host. */
export function repoPath(dir: string, rel: string): string {
  return `${dir}/${rel.split('\\').join('/')}`
}

function testFiles(): string[] {
  return ['src', 'integration']
    .flatMap(dir => readdirSync(join(WEBSITE, dir), { recursive: true, encoding: 'utf8' }).map(rel => repoPath(dir, rel)))
    .filter(rel => /\.test\.tsx?$/.test(rel) && !rel.includes('node_modules'))
    .sort()
}

const frozen = (baseline as { files: Record<string, string[]> }).files

describe('carried mock answers', () => {
  const found = new Map<string, string[]>()
  for (const rel of testFiles()) {
    const source = readFileSync(join(WEBSITE, rel), 'utf8')
    if (!/\.mock(ResolvedValue|RejectedValue|ReturnValue|Implementation)(Once)?\(/.test(source)) continue
    const carried = carriedMockAnswers(source, rel)
    if (carried.length) found.set(rel, carried)
  }

  it('adds no mock answer that outlives its test', () => {
    const added = [...found].flatMap(([rel, names]) =>
      names.filter(name => !(frozen[rel] ?? []).includes(name)).map(name => `${rel}: ${name}`))
    expect(added, 'Set or reset these in beforeEach: vi.resetAllMocks() with vi.fn(impl) defaults, or a captureMockDefaults() restorer').toEqual([])
  })

  it('keeps no baseline entry the tree no longer carries', () => {
    const stale = Object.entries(frozen).flatMap(([rel, names]) =>
      names.filter(name => !(found.get(rel) ?? []).includes(name)).map(name => `${rel}: ${name}`))
    expect(stale, 'Remove these from carriedMockAnswers.baseline.json').toEqual([])
  })
})

describe('carriedMockAnswers', () => {
  const header = "import { api } from '../api/client'\n"

  it('flags an answer one test sets and another test leaves to chance', () => {
    expect(carriedMockAnswers(`${header}
beforeEach(() => { vi.clearAllMocks() })
it('empty list', () => { vi.mocked(api.listInstances).mockResolvedValue({ instances: [] }) })
it('edits a crew', () => { render() })
`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['set in beforeEach', "beforeEach(() => { vi.mocked(api.listInstances).mockResolvedValue({ instances: [] }) })"],
    ['reset in beforeEach', 'beforeEach(() => { vi.mocked(api.listInstances).mockReset() })'],
    ['every mock reset in beforeEach', 'beforeEach(() => { vi.resetAllMocks() })'],
  ])('keeps an answer %s per test', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}
it('empty list', () => { vi.mocked(api.listInstances).mockResolvedValue({ instances: [] }) })
it('edits a crew', () => { render() })
`)).toEqual([])
  })

  it.each([
    ['a spy', "vi.spyOn(api, 'listInstances').mockResolvedValue({ instances: [] })"],
    ['a mock local to the test', 'const local = vi.fn(); local.mockResolvedValue(1)'],
  ])('ignores %s', (_label, line) => {
    expect(carriedMockAnswers(`${header}
it('one', () => { ${line} })
it('two', () => { render() })
`)).toEqual([])
  })

  it('ignores a mock every test sets for itself', () => {
    expect(carriedMockAnswers(`${header}
it('one', () => { vi.mocked(api.listInstances).mockResolvedValue({ instances: [] }) })
it.each([1, 2])('two %s', () => { vi.mocked(api.listInstances).mockResolvedValue({ instances: [1] }) })
`)).toEqual([])
  })

  const two = (first: string, second = 'render()') => `it('one', () => { ${first} })\nit('two', () => { ${second} })\n`
  const once = "vi.mocked(api.listInstances).mockResolvedValueOnce({ instances: [] })"
  const persistent = "vi.mocked(api.listInstances).mockResolvedValue({ instances: [] })"

  it('flags a one-shot answer no hook resets', () => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { vi.clearAllMocks() })\n${two(once)}`)).toEqual(['api.listInstances'])
  })

  it('flags a one-shot answer a beforeEach only re-answers', () => {
    // A persistent answer leaves the queue in front of it: the next call still gets the stale one-shot answer.
    expect(carriedMockAnswers(`${header}beforeEach(() => { ${persistent} })\n${two(once)}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['every mock', 'vi.resetAllMocks()'],
    ['that mock', 'vi.mocked(api.listInstances).mockReset()'],
  ])('keeps a one-shot answer per test when %s is reset in beforeEach', (_label, reset) => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { ${reset} })\n${two(once)}`)).toEqual([])
  })

  it('keeps a one-shot answer per test when restored in beforeEach', () => {
    expect(carriedMockAnswers(`${header}const restore = captureMockDefaults(api)\nbeforeEach(restore)\n${two(once)}`)).toEqual([])
  })

  it('flags an answer a sibling describe\'s reset does not cover', () => {
    expect(carriedMockAnswers(`${header}
describe('a', () => { beforeEach(() => { vi.resetAllMocks() }); it('sets', () => { ${persistent} }) })
describe('b', () => { it('reads', () => { render() }) })
`)).toEqual(['api.listInstances'])
  })

  it('keeps an answer reset in its own describe', () => {
    expect(carriedMockAnswers(`${header}
describe('a', () => { beforeEach(() => { vi.resetAllMocks() }); ${two(persistent)} })
`)).toEqual([])
  })

  it('keeps an answer reset in an enclosing describe', () => {
    expect(carriedMockAnswers(`${header}
describe('outer', () => { beforeEach(() => { vi.resetAllMocks() }); describe('inner', () => { ${two(persistent)} }) })
`)).toEqual([])
  })

  it('flags an answer a nested describe\'s reset does not cover', () => {
    expect(carriedMockAnswers(`${header}
describe('outer', () => {
  describe('inner', () => { beforeEach(() => { vi.resetAllMocks() }); it('sets', () => { ${persistent} }) })
  it('reads', () => { render() })
})
`)).toEqual(['api.listInstances'])
  })

  it('flags an answer a sibling describe\'s restorer does not cover', () => {
    expect(carriedMockAnswers(`${header}const restore = captureMockDefaults(api)
describe('a', () => { beforeEach(restore); it('sets', () => { ${persistent} }) })
describe('b', () => { it('reads', () => { render() }) })
`)).toEqual(['api.listInstances'])
  })

  it('keeps an answer reset in afterEach', () => {
    expect(carriedMockAnswers(`${header}afterEach(() => { vi.resetAllMocks() })\n${two(persistent)}`)).toEqual([])
  })

  it('keys a Windows path with forward slashes', () => {
    expect(repoPath('src', 'test\\Foo.test.tsx')).toBe('src/test/Foo.test.tsx')
  })

  it('ignores a mock a hook reassigns', () => {
    expect(carriedMockAnswers(`${header}
let write: ReturnType<typeof vi.fn>
beforeEach(() => { write = vi.fn(async () => {}) })
it('refused', () => { write.mockRejectedValue(new Error('no')) })
it('ok', () => { render() })
`)).toEqual([])
  })
})
