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
 *  - a `vi.spyOn` spy, or a `vi.fn()` local to the test that the test does not
 *    store on a shared holder. One it stores there (`api.listInstances = local`),
 *    itself or through helpers it calls (at any depth), stays there through a reset or a
 *    restorer, so only a hook that assigns that holder again, or empties it
 *    with `for (const k of Object.keys(api)) delete api[k]` or
 *    `Object.keys(api).forEach(k => delete api[k])`, keeps it per test,
 *    or the test itself putting back a value that is not its own new mock, in a
 *    `finally` or an `onTestFinished` callback. A hook's call to a function a
 *    relative import names (`resetCase()` from `'../test/setup'`) counts as the
 *    assignment that function makes, itself or through a function of its own
 *    module it calls, to an exported `let` the test file imports too.
 * A hook's assignment to a holder clears an answer only when it drops the mock: a
 * new mock, a literal, a function or a factory's result. Putting a saved mock back
 * (`api.x = original`) undoes a test's own mock on `api.x` but keeps the answer
 * set on `original`; reset it after the put-back through the holder
 * (`vi.mocked(api.x).mockReset()`) or with `vi.resetAllMocks()`, since resets are
 * matched by the holder path. Putting a saved whole holder back (`api = saved`)
 * undoes neither. Accepted limits: a reset through the saved alias
 * (`vi.mocked(original).mockReset()`) is not credited, a hook that sets an answer
 * and then puts that mock back is flagged even when no test touches the mock (a
 * deliberate over-flag), a put-back under a condition is not seen, and a
 * `vi.resetAllMocks()` after a put-back forgets it, so a renewal above the put-back
 * still undoes a test's own mock stored below it.
 * A put-back is a value read off a module-level `const` saved from a holder
 * (`const original = api.listInstances`); any other value counts as a new one.
 * A hook keeps an answer only with a statement that runs every time the hook
 * does: not under a branch, after an early `return` or `throw`, or inside a
 * callback. A name means the mock its own `describe` declares, so a hook's
 * reset or restorer covers a test only when both see the same declaration.
 * An answer a hook sets can be carried too: a one-shot answer an `afterEach`
 * queues reaches the test after it, and an answer a `beforeEach` sets under a
 * condition reaches the tests it skipped the set for.
 *
 * shortcut: the scan sees setters written in the test file only (not ones a
 * shared helper module makes, nor one a helper applies to a mock it is handed
 * as an argument). It also skips a setter on a name the test declares itself
 * (`const { api } = await import(...)`) and on a `vi.spyOn` of a function that
 * is already a mock, and cannot tell a one-shot answer the test itself consumed
 * from one it left queued. It takes a persistent answer an `afterEach` sets to
 * be the mock's factory default put back, and does not follow one an
 * unconditional `beforeEach` sets into the tests of another `describe`, nor a
 * mock a test stores on a global (`window`, `Element.prototype`), nor a mock a
 * helper stores that no test or hook visibly calls (`H.install()`). It credits a
 * test's put-back without checking that it comes after the store, and takes a
 * factory's result or an object literal a hook assigns to a holder to hold new
 * mocks (`api = { ...saved }` keeps the old ones). Upgrade if a
 * carried answer slips through that way.
 *
 * The baseline freezes the files that carried answers when this ratchet landed.
 * It may only shrink: a fixed entry must be removed, and a new carried answer
 * fails.
 */
import { describe, it, expect } from 'vitest'
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join } from 'node:path'
import ts from 'typescript'
import baseline from './carriedMockAnswers.baseline.json'

const WEBSITE = join(__dirname, '..', '..')
const SETTERS = new Set(['mockResolvedValue', 'mockRejectedValue', 'mockReturnValue', 'mockImplementation', 'mockThrow', 'mockReturnThis'])
const ONCE_SETTERS = new Set(['mockResolvedValueOnce', 'mockRejectedValueOnce', 'mockReturnValueOnce', 'mockImplementationOnce', 'mockThrowOnce'])
/** A test file with none of these sets no mock answer and makes no mock to store, so the scan skips it. */
export const SETTER_CALL = /\.mock(ResolvedValue|RejectedValue|ReturnValue|Implementation|Throw)(Once)?\(|\.mockReturnThis\(|\bvi\s*\.\s*(fn|spyOn)\b/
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

/**
 * The name a value is read off: `api` for `api.x`, `vi.mocked(api).x` or `api.x.mockClear()`, which hand back the
 * mock itself; null for anything else (a call, a literal, a function, an expression).
 */
function readRoot(value: ts.Expression, sf: ts.SourceFile): string | null {
  let e = unwrap(value)
  for (;;) {
    if (isViMocked(e, sf)) e = unwrap(e.arguments[0])
    else if (ts.isCallExpression(e) && ts.isPropertyAccessExpression(e.expression) && /^mock[A-Z]/.test(e.expression.name.text)) {
      e = unwrap(e.expression.expression)
    } else if (ts.isPropertyAccessExpression(e) || ts.isElementAccessExpression(e)) e = unwrap(e.expression)
    else break
  }
  return ts.isIdentifier(e) && e.text !== 'undefined' ? e.text : null
}

/**
 * A module-level `const` whose value is read off a holder (`const original = api.listInstances`) is a saved copy:
 * assigning it, or a read off it, to a holder puts the old mock back. Any other value may be new, so it counts as one.
 */
const savedCopyName = (node: ts.VariableDeclaration, sf: ts.SourceFile): string | null =>
  ts.isIdentifier(node.name) && node.initializer && ts.isVariableDeclarationList(node.parent)
    && (node.parent.flags & ts.NodeFlags.Const) !== 0 && readRoot(node.initializer, sf) !== null ? node.name.text : null

/** A `vi.fn()` or `vi.spyOn()` made right there, under any setter chain, is new to the test. */
function isFreshMock(expr: ts.Expression, sf: ts.SourceFile): boolean {
  let e = unwrap(expr)
  while (ts.isCallExpression(e) && ts.isPropertyAccessExpression(e.expression) && /^mock[A-Z]/.test(e.expression.name.text)) {
    e = unwrap(e.expression.expression)
  }
  return ts.isCallExpression(e) && /^vi\.(fn|spyOn)$/.test(e.expression.getText(sf).replace(/\s+/g, ''))
}

/** The holder emptied by an exact `Object.keys(holder)` for-of or `forEach` delete; else undefined. */
function emptiedHolder(node: ts.ForOfStatement | ts.CallExpression, sf: ts.SourceFile): string | undefined {
  let keys: ts.Expression
  let parameter: ts.BindingName | undefined
  let body: ts.Statement | ts.ConciseBody
  if (ts.isForOfStatement(node)) {
    keys = unwrap(node.expression)
    parameter = ts.isVariableDeclarationList(node.initializer) && node.initializer.declarations.length === 1
      ? node.initializer.declarations[0].name : undefined
    body = node.statement
  } else {
    const expression = unwrap(node.expression)
    if (!ts.isPropertyAccessExpression(expression) || expression.name.text !== 'forEach'
      || node.arguments.length !== 1) return undefined
    keys = unwrap(expression.expression)
    const callback = node.arguments[0]
    if (!(ts.isArrowFunction(callback) || ts.isFunctionExpression(callback)) || callback.parameters.length !== 1) return undefined
    parameter = callback.parameters[0].name
    body = callback.body
  }
  if (!parameter || !ts.isIdentifier(parameter) || !ts.isCallExpression(keys)
    || keys.expression.getText(sf) !== 'Object.keys' || keys.arguments.length !== 1) return undefined
  const holder = keys.arguments[0].getText(sf)
  const statement = ts.isBlock(body) && body.statements.length === 1 ? body.statements[0] : body
  const expression = ts.isExpressionStatement(statement) ? statement.expression : statement
  const deleted = ts.isDeleteExpression(expression) ? unwrap(expression.expression) : undefined
  return deleted && ts.isElementAccessExpression(deleted) && deleted.expression.getText(sf) === holder
    && deleted.argumentExpression.getText(sf) === parameter.text ? holder : undefined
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
type ResetCreditStep =
  | { kind: 'call' | 'putBack' | 'renew' | 'reset' | 'sureSet'; name: string }
  | { kind: 'resetAll' }
  /** An assignment, a renewal or a put-back once the file's saved copies are all known; `own` are the names its function declares. */
  | { kind: 'assign'; name: string; value: ts.Expression; own: Set<string> }

/** What one test, hook or module-level helper does to mocks. */
interface MockWrites {
  /** Persistent answers it sets. */
  sets: Set<string>
  /** A hook's persistent answers it sets every time it runs, as its replayed steps leave them. */
  sureSets: Set<string>
  /** One-shot (`...Once`) answers it queues. */
  queues: Set<string>
  /** A hook's mocks it resets (`mockReset`, `mockRestore`) or renews by assignment, every time it runs, as its replayed steps leave them. */
  resets: Set<string>
  /** Holders it assigns, every time it runs: `api.x = ...` or `api = ...`. */
  reassigns: Set<string>
  /** Holders a hook assigns a new value or empties, every time it runs, as its replayed steps leave them: not a put-back such as `api.x = original`. */
  renews: Set<string>
  /** Holders a test, or a helper it calls, points at a new mock (`api.x = vi.fn()`); only a reassignment undoes that. */
  replaces: Set<string>
  /** Identifiers it calls: helpers and `captureMockDefaults` restorers. */
  calls: Set<string>
  /** Identifiers it calls every time it runs. */
  sureCalls: Set<string>
  /** Holders a test puts back every time it runs, in a `finally` or an `onTestFinished` callback. */
  restores: Set<string>
  /** Guaranteed reset-like effects in source order for hooks and helpers. */
  resetSteps: ResetCreditStep[]
  /** Whether a hook runs `vi.resetAllMocks()` every time it runs, itself or through its helpers. */
  resetsAll: boolean
}

interface Hook extends MockWrites {
  scope: number; kind: 'before' | 'after'
  /** Holders it puts back that no later step renews, resets or sets again, as its replayed steps leave them. */
  putBacks: Set<string>
}
interface TestCase extends MockWrites { scope: number }

/**
 * The names a test, hook or helper declares itself, those of them that hold a mock made right there,
 * and its `const m = vi.mocked(api)` aliases, which name `m.x` as `api.x` inside that function only.
 */
interface Locals {
  names: Set<string>; freshMocks: Set<string>; aliases: Map<string, string>
  /** Every name the hook or helper declares, parameters included: one shadows a saved copy of that name. */
  own: Set<string>
  /** A test's guaranteed assignments in a `finally` or `onTestFinished`, judged once the whole test is read. */
  putBack: { name: string; value: ts.Expression }[]
}

const noLocals = (names = new Set<string>()): Locals => ({ names, freshMocks: new Set(), aliases: new Map(), own: new Set(), putBack: [] })

/** A function's parameter names: a mock passed in is the caller's to name, not this scan's. */
function paramNames(fn: ts.Node | undefined): Set<string> {
  const names = new Set<string>()
  if (!fn || !(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn) || ts.isFunctionDeclaration(fn))) return names
  const collect = (n: ts.Node) => { if (ts.isIdentifier(n)) names.add(n.text); else ts.forEachChild(n, collect) }
  for (const param of fn.parameters) collect(param.name)
  return names
}

function declaredNames(binding: ts.BindingName): string[] {
  const names: string[] = []
  const collect = (n: ts.Node) => { if (ts.isIdentifier(n)) names.push(n.text); else ts.forEachChild(n, collect) }
  collect(binding)
  return names
}

/** Whether `node` can end its function early, with a `return` or `throw` outside any nested function. */
function mayExit(node: ts.Node): boolean {
  if (ts.isReturnStatement(node) || ts.isThrowStatement(node)) return true
  if (ts.isFunctionLike(node) || ts.isClassLike(node)) return false
  return ts.forEachChild(node, c => mayExit(c) || undefined) ?? false
}

const SHORT_CIRCUIT = new Set([
  ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken, ts.SyntaxKind.BarBarEqualsToken, ts.SyntaxKind.QuestionQuestionEqualsToken,
])

/** The children of `node` that may not run when `node` does. */
function branches(node: ts.Node): (child: ts.Node) => boolean {
  if (ts.isFunctionLike(node) || ts.isClassLike(node) || ts.isIterationStatement(node, false)) return () => true
  if (ts.isIfStatement(node)) return c => c !== node.expression
  if (ts.isConditionalExpression(node)) return c => c !== node.condition
  if (ts.isBinaryExpression(node) && SHORT_CIRCUIT.has(node.operatorToken.kind)) return c => c === node.right
  if (ts.isSwitchStatement(node)) return c => c === node.caseBlock
  if (ts.isTryStatement(node)) return c => c === node.catchClause
  return () => false
}

/** The identifier a mock name starts from: `api` for `api.listInstances`. */
const nameRoot = (name: string) => /^[A-Za-z_$][\w$]*/.exec(name)?.[0] ?? ''

const isHolderOrDescendant = (name: string, holder: string) =>
  name === holder || name.startsWith(`${holder}.`) || name.startsWith(`${holder}[`)

/** A put-back invalidates reset-like credit earned on that holder or anything below it. */
function dropResetCredits(name: string, ...credits: Set<string>[]) {
  for (const credit of credits) {
    for (const candidate of credit) if (isHolderOrDescendant(candidate, name)) credit.delete(candidate)
  }
}

const noWrites = (): MockWrites => ({
  sets: new Set(), sureSets: new Set(), queues: new Set(), resets: new Set(), reassigns: new Set(), renews: new Set(), replaces: new Set(),
  calls: new Set(), sureCalls: new Set(), restores: new Set(), resetSteps: [], resetsAll: false,
})

/** The assignments `body` makes every time it runs: its expression statements up to one that can exit. */
function sureAssignments(body: ts.ConciseBody): ts.BinaryExpression[] {
  const found: ts.BinaryExpression[] = []
  const take = (e: ts.Expression) => {
    const x = unwrap(e)
    if (ts.isBinaryExpression(x) && x.operatorToken.kind === ts.SyntaxKind.EqualsToken) found.push(x)
  }
  if (!ts.isBlock(body)) { take(body); return found }
  for (const statement of body.statements) {
    if (mayExit(statement)) break
    if (ts.isExpressionStatement(statement)) take(statement.expression)
  }
  return found
}

type ModuleReassignStep = { kind: 'call' | 'putBack' | 'renew'; name: string }
/** One assignment a module function makes to an exported `let`: a new value, or a saved one put back. */
export type ModuleReassign = { kind: 'putBack' | 'renew'; name: string }

/**
 * The assignments to module-level `let`s each function of a module makes every time it runs, in source
 * order, itself or through a function of the same module it calls every time (one level): `installBridge`
 * and a reset that calls it both give `bridge` a new value, and `putBack` puts a saved one back. Only
 * exported names, the ones a test file can import.
 */
export function moduleReassigns(source: string, fileName = 'x.ts'): Map<string, ModuleReassign[]> {
  const sf = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true,
    fileName.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  const exported = (s: ts.Statement) => ts.canHaveModifiers(s) && !!ts.getModifiers(s)?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)
  const lets = new Set<string>()
  const saved = new Set<string>()
  const bodies = new Map<string, ts.ConciseBody>()
  for (const statement of sf.statements) {
    if (ts.isVariableStatement(statement)) {
      const isLet = (statement.declarationList.flags & ts.NodeFlags.Let) !== 0
      for (const d of statement.declarationList.declarations) {
        if (isLet && exported(statement)) for (const name of declaredNames(d.name)) lets.add(name)
        const savedName = savedCopyName(d, sf)
        if (savedName) saved.add(savedName)
        if (ts.isIdentifier(d.name) && d.initializer && (ts.isArrowFunction(d.initializer) || ts.isFunctionExpression(d.initializer))) {
          bodies.set(d.name.text, d.initializer.body)
        }
      }
    }
    if (ts.isFunctionDeclaration(statement) && statement.name && statement.body) bodies.set(statement.name.text, statement.body)
  }
  const direct = new Map<string, ModuleReassignStep[]>()
  for (const [name, body] of bodies) {
    const steps: ModuleReassignStep[] = []
    // A parameter or local of the function's own shadows a saved copy of the same name.
    const own = paramNames(body.parent)
    if (ts.isBlock(body)) {
      for (const statement of body.statements) {
        if (ts.isVariableStatement(statement)) for (const d of statement.declarationList.declarations) for (const n of declaredNames(d.name)) own.add(n)
        if (ts.isFunctionDeclaration(statement) && statement.name) own.add(statement.name.text)
      }
    }
    // A call counts only as a statement of a block body, as on main, and only when it names no parameter or local.
    const take = (expression: ts.Expression, isStatement: boolean) => {
      const e = unwrap(expression)
      if (ts.isBinaryExpression(e) && e.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
        const left = unwrap(e.left)
        if (ts.isIdentifier(left) && lets.has(left.text)) {
          const root = readRoot(e.right, sf)
          steps.push({ kind: root && saved.has(root) && !own.has(root) ? 'putBack' : 'renew', name: left.text })
        }
      } else if (isStatement && ts.isCallExpression(e) && ts.isIdentifier(e.expression) && !own.has(e.expression.text)) {
        steps.push({ kind: 'call', name: e.expression.text })
      }
    }
    if (ts.isBlock(body)) {
      for (const statement of body.statements) {
        if (mayExit(statement)) break
        if (ts.isExpressionStatement(statement)) take(statement.expression, true)
      }
    } else take(body, false)
    direct.set(name, steps)
  }
  const flatten = (steps: ModuleReassignStep[], into: ModuleReassign[], includeCalls: boolean) => {
    for (const step of steps) {
      if (step.kind !== 'call') into.push({ kind: step.kind, name: step.name })
      else if (includeCalls) flatten(direct.get(step.name) ?? [], into, false)
    }
  }
  const result = new Map<string, ModuleReassign[]>()
  for (const [name, steps] of direct) {
    const effects: ModuleReassign[] = []
    flatten(steps, effects, true)
    if (effects.length) result.set(name, effects)
  }
  return result
}

/**
 * The mocks a test file's tests set that outlive the test, by name. `imported` reads the module a relative
 * import names (`'../test/setup'`), when the caller can, so a helper from there that reassigns a holder
 * the file also imports counts as the reassignment it is.
 */
export function carriedMockAnswers(source: string, fileName = 'x.test.tsx', imported?: (specifier: string) => string | undefined): string[] {
  const sf = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true,
    fileName.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  // Lexical describe scopes: a hook applies to the tests of its own scope and of every scope inside it.
  const parentOf: number[] = [-1]
  const hooks: Hook[] = []
  const tests: TestCase[] = []
  // The names each scope declares or imports; the helpers and restorers among them are keyed by `scope:name`.
  const declared = new Map<number, Set<string>>()
  const helpers = new Map<string, MockWrites>()
  const restorers = new Map<string, { prefixes: string[]; names: string[] }>()
  const savedCopies = new Map<string, true>()
  const named = (expr: ts.Expression, locals: Locals) => {
    const name = mockName(expr, sf)
    const alias = locals.aliases.get(nameRoot(name))
    return alias === undefined ? name : alias + name.slice(nameRoot(name).length)
  }
  const declare = (scope: number, name: string) => {
    if (!declared.has(scope)) declared.set(scope, new Set())
    declared.get(scope)!.add(name)
  }

  const chain = (scope: number) => { const ids: number[] = []; for (let s = scope; s >= 0; s = parentOf[s]) ids.push(s); return ids }
  // The scope whose declaration or import `name` means when read from `scope`; -1 for a global.
  const bindingOf = (name: string, scope: number) => chain(scope).find(s => declared.get(s)?.has(name)) ?? -1

  function visit(node: ts.Node, ctx: Context, scope: number, writes: MockWrites | null, locals: Locals, maybe = false) {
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
        const hook: Hook = { ...noWrites(), scope, kind: fn === 'beforeEach' ? 'before' : 'after', putBacks: new Set() }
        hooks.push(hook)
        for (const arg of node.arguments) if (ts.isIdentifier(arg)) {
          hook.calls.add(arg.text)
          hook.sureCalls.add(arg.text)
          hook.resetSteps.push({ kind: 'call', name: arg.text })
        }
        if (body) visit(body.body, 'hook', scope, hook, { ...noLocals(new Set(locals.names)), own: paramNames(body) })
        return
      }
      if (body && TEST_FNS.has(fn)) {
        const test: TestCase = { ...noWrites(), scope }
        tests.push(test)
        // A test's parameters are not its own: `it.each` hands it the table's values, mocks included.
        const testLocals = noLocals(new Set(locals.names))
        // The body itself, as a hook's is: entered through the function node, all of it would read as maybe.
        ts.forEachChild(node, c => c === body ? visit(body.body, 'test', scope, test, testLocals) : visit(c, ctx, scope, writes, testLocals))
        // A put-back of the test's own new mock is no put-back.
        for (const { name, value } of testLocals.putBack) {
          if (!isFreshMock(value, sf) && !(ts.isIdentifier(value) && testLocals.freshMocks.has(value.text))) test.restores.add(name)
        }
        return
      }
      // `onTestFinished` runs its callback after the test whatever the test did.
      if (ctx === 'test' && fn === 'onTestFinished' && body && !maybe) {
        for (const a of sureAssignments(body.body)) locals.putBack.push({ name: named(a.left, locals), value: unwrap(a.right) })
      }
      if (ctx !== 'module' && writes && ts.isIdentifier(node.expression)) {
        writes.calls.add(node.expression.text)
        if (!maybe) {
          writes.sureCalls.add(node.expression.text)
          if (ctx === 'hook' || ctx === 'helper') writes.resetSteps.push({ kind: 'call', name: node.expression.text })
        }
      }
      if (ctx !== 'module' && writes && ts.isPropertyAccessExpression(node.expression)) {
        const method = node.expression.name.text
        const receiver = node.expression.expression
        if (node.expression.getText(sf) === 'vi.resetAllMocks' && !maybe && (ctx === 'hook' || ctx === 'helper')) {
          writes.resetSteps.push({ kind: 'resetAll' })
        }
        const once = ONCE_SETTERS.has(method)
        if (RESETTERS.has(method)) {
          if (!maybe && (ctx === 'hook' || ctx === 'helper')) writes.resetSteps.push({ kind: 'reset', name: named(receiver, locals) })
        } else if (SETTERS.has(method) || once) {
          const root = rootIdentifier(receiver, sf)
          if (!isFreshMock(receiver, sf) && !(root && locals.names.has(root))) {
            const name = named(receiver, locals)
            ;(once ? writes.queues : writes.sets).add(name)
            if (!once && !maybe && (ctx === 'hook' || ctx === 'helper')) writes.resetSteps.push({ kind: 'sureSet', name })
          }
        }
      }
    }
    if (ctx === 'module') {
      if (ts.isImportDeclaration(node)) {
        const bindings = node.importClause
        if (bindings?.name) declare(scope, bindings.name.text)
        const named = bindings?.namedBindings
        if (named && ts.isNamespaceImport(named)) declare(scope, named.name.text)
        if (named && ts.isNamedImports(named)) for (const element of named.elements) declare(scope, element.name.text)
        const specifier = ts.isStringLiteral(node.moduleSpecifier) ? node.moduleSpecifier.text : ''
        const module = imported && specifier.startsWith('.') && named && ts.isNamedImports(named) ? imported(specifier) : undefined
        if (module !== undefined && named && ts.isNamedImports(named)) {
          // The module's own names, as this file imports them: `{ bridge as b }` reads `bridge` as `b`.
          const local = new Map(named.elements.map(e => [(e.propertyName ?? e.name).text, e.name.text]))
          for (const [fnName, effects] of moduleReassigns(module, specifier)) {
            const as = local.get(fnName)
            const steps = effects.flatMap(({ kind, name }) => local.has(name) ? [{ kind, name: local.get(name)! }] : [])
            if (!as || !steps.length) continue
            helpers.set(`${scope}:${as}`, { ...noWrites(), reassigns: new Set(steps.map(s => s.name)), resetSteps: steps })
          }
        }
      }
      if (ts.isVariableDeclaration(node)) for (const name of declaredNames(node.name)) declare(scope, name)
      const savedName = ts.isVariableDeclaration(node) ? savedCopyName(node, sf) : null
      if (savedName) savedCopies.set(`${scope}:${savedName}`, true)
      if (ts.isFunctionDeclaration(node) && node.name) declare(scope, node.name.text)
      const helper = ts.isFunctionDeclaration(node) && node.name ? { name: node.name.text, fn: node, body: node.body }
        : ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
          && (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))
          ? { name: node.name.text, fn: node.initializer, body: node.initializer.body } : null
      if (helper?.body) {
        const helperWrites = noWrites()
        helpers.set(`${scope}:${helper.name}`, helperWrites)
        visit(helper.body, 'helper', scope, helperWrites, { ...noLocals(paramNames(helper.fn)), own: paramNames(helper.fn) })
        return
      }
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
        && ts.isCallExpression(node.initializer) && calleeRoot(node.initializer.expression) === 'captureMockDefaults'
        && node.initializer.arguments.length) {
        restorers.set(`${scope}:${node.name.text}`, capturedNames(node.initializer.arguments[0], sf))
      }
    }
    if (writes && ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
      const root = rootIdentifier(node.left, sf)
      const value = unwrap(node.right)
      const name = named(node.left, locals)
      // Putting the original mock back undoes a test's replacement but keeps the answer set on that mock,
      // and a reset or answer the hook gave the holder's mock before then went to the one it replaced.
      if ((ctx === 'hook' || ctx === 'helper') && !maybe) {
        writes.reassigns.add(name)
        writes.resetSteps.push({ kind: 'assign', name, value, own: locals.own })
      }
      // A test's own mock, or one a helper it calls makes, stored on a holder the file imports or declares
      // outlives the test.
      if ((ctx === 'test' || ctx === 'helper') && root && !locals.names.has(root) && bindingOf(nameRoot(name), scope) >= 0
        && (isFreshMock(value, sf) || (ts.isIdentifier(value) && locals.freshMocks.has(value.text)))) {
        writes.replaces.add(name)
      }
    }
    // An exact `Object.keys(api)` for-of or forEach delete in a hook or helper empties the holder,
    // as assigning it would: every `api.x` a test put there is gone.
    if ((ctx === 'hook' || ctx === 'helper') && writes && !maybe
      && (ts.isForOfStatement(node) || ts.isCallExpression(node))) {
      const holder = emptiedHolder(node, sf)
      if (holder) {
        writes.reassigns.add(holder)
        writes.resetSteps.push({ kind: 'renew', name: holder })
      }
    }
    if (ctx !== 'module' && ts.isVariableDeclaration(node)) for (const name of declaredNames(node.name)) locals.own.add(name)
    if (ctx !== 'module' && ts.isFunctionDeclaration(node) && node.name) locals.own.add(node.name.text)
    if (ctx !== 'module' && ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)
      && node.initializer && isViMocked(unwrap(node.initializer), sf)) {
      locals.aliases.set(node.name.text, named((unwrap(node.initializer) as ts.CallExpression).arguments[0], locals))
    } else if (ctx !== 'module' && ts.isVariableDeclaration(node)) {
      const fresh = ts.isIdentifier(node.name) && node.initializer !== undefined && isFreshMock(node.initializer, sf)
      if (fresh) { locals.freshMocks.add(node.name.getText(sf)); locals.names.add(node.name.getText(sf)) }
      // A helper's `const { api } = await import(...)` is the shared module mock, so only a test or hook
      // treats the names it declares as its own.
      if (ctx !== 'helper') for (const name of declaredNames(node.name)) locals.names.add(name)
    }
    if ((ctx === 'test' || ctx === 'hook') && ts.isFunctionDeclaration(node) && node.name) locals.names.add(node.name.text)
    // A test's `finally` runs whatever its `try` did.
    if (ctx === 'test' && writes && ts.isTryStatement(node) && node.finallyBlock) {
      ts.forEachChild(node, c => visit(c, ctx, scope, writes, locals, maybe || c === node.catchClause))
      if (!maybe) for (const a of sureAssignments(node.finallyBlock)) locals.putBack.push({ name: named(a.left, locals), value: unwrap(a.right) })
      return
    }
    if (ctx !== 'module' && writes && ts.isBlock(node)) {
      // A statement after one that can return or throw may not run.
      let skipped = maybe
      for (const statement of node.statements) {
        visit(statement, ctx, scope, writes, locals, skipped)
        skipped ||= mayExit(statement)
      }
      return
    }
    const sometimes = ctx !== 'module' && writes ? branches(node) : () => false
    ts.forEachChild(node, c => visit(c, ctx, scope, writes, locals, maybe || sometimes(c)))
  }

  visit(sf, 'module', 0, null, noLocals())

  const sameMock = (name: string, a: number, b: number) => bindingOf(nameRoot(name), a) === bindingOf(nameRoot(name), b)
  const resolve = <T>(table: Map<string, T>, name: string, scope: number) => {
    const at = bindingOf(name, scope)
    const found = table.get(`${at}:${name}`)
    return found === undefined ? undefined : { scope: at, value: found }
  }

  // The holders a helper points at a new mock, itself or through the helpers it calls, at any depth: a test
  // that calls `render()`, which calls `build()`, stores `build()`'s mock as surely as one calling `build()`.
  const replacesOf = (helper: MockWrites, scope: number, seen = new Set<MockWrites>()): Set<string> => {
    const all = new Set(helper.replaces)
    if (seen.has(helper)) return all
    seen.add(helper)
    for (const name of helper.calls) {
      const inner = resolve(helpers, name, scope)
      if (inner) for (const m of replacesOf(inner.value, inner.scope, seen)) all.add(m)
    }
    return all
  }

  // A test charges a helper it calls with the answers it sets and the mocks it stores; resets matter only in hooks.
  // One nobody visibly calls (a callback, a helper of a helper) is charged to a test of its own at the top scope.
  const called = new Set<MockWrites>()
  const absorb = (into: MockWrites & { scope: number }) => {
    for (const name of into.calls) {
      const found = resolve(helpers, name, into.scope)
      if (!found) continue
      const helper = found.value
      called.add(helper)
      for (const k of ['sets', 'queues'] as const) for (const m of helper[k]) into[k].add(m)
      for (const m of replacesOf(helper, found.scope)) into.replaces.add(m)
    }
  }
  // Read off a saved copy the assignment's own function does not shadow.
  const putsBack = (step: { value: ts.Expression; own: Set<string> }, scope: number) => {
    const root = readRoot(step.value, sf)
    return root !== null && !step.own.has(root) && resolve(savedCopies, root, scope) !== undefined
  }
  const absorbHook = (hook: Hook) => {
    for (const name of hook.calls) {
      const found = resolve(helpers, name, hook.scope)
      if (!found) continue
      called.add(found.value)
      for (const k of ['sets', 'queues'] as const) for (const m of found.value[k]) hook[k].add(m)
      for (const m of replacesOf(found.value, found.scope)) hook.replaces.add(m)
    }
    // A put-back stays live until the same holder, or one above it, is renewed or reset.
    const clearPutBacks = (name: string) => {
      for (const p of hook.putBacks) if (isHolderOrDescendant(p, name)) hook.putBacks.delete(p)
    }
    // A helper the hook calls is credited with its own steps only, as on main; a helper it calls in turn is not.
    const replay = (steps: ResetCreditStep[], scope: number, nested = false) => {
      for (const assigned of steps) {
        const step = assigned.kind === 'assign' ? { kind: putsBack(assigned, scope) ? 'putBack' as const : 'renew' as const, name: assigned.name } : assigned
        if (step.kind === 'renew') { hook.resets.add(step.name); hook.renews.add(step.name); clearPutBacks(step.name) }
        else if (step.kind === 'reset') { hook.resets.add(step.name); clearPutBacks(step.name) }
        else if (step.kind === 'sureSet') { hook.sureSets.add(step.name) }
        else if (step.kind === 'putBack') {
          dropResetCredits(step.name, hook.resets, hook.sureSets, hook.renews)
          hook.putBacks.add(step.name)
        } else if (step.kind === 'resetAll') { hook.resetsAll = true; hook.putBacks.clear() }
        else if (!nested) {
          const found = resolve(helpers, step.name, scope)
          if (!found) continue
          for (const k of ['sets', 'queues', 'reassigns'] as const) for (const m of found.value[k]) hook[k].add(m)
          replay(found.value.resetSteps, found.scope, true)
        }
      }
    }
    replay(hook.resetSteps, hook.scope)
  }
  hooks.forEach(absorbHook)
  tests.forEach(absorb)
  for (const helper of helpers.values()) {
    if (!called.has(helper) && (helper.sets.size || helper.queues.size)) tests.push({ ...helper, replaces: new Set(), calls: new Set(), sureCalls: new Set(), scope: 0 })
  }

  const applicable = (scope: number, kind: Hook['kind']) => {
    const ids = new Set(chain(scope))
    return hooks.filter(h => h.kind === kind && ids.has(h.scope))
  }
  const restoredBy = (hook: Hook, name: string, scope: number) => [...hook.sureCalls].some(fn => {
    const restorer = resolve(restorers, fn, hook.scope)
    if (!restorer || !sameMock(name, restorer.scope, scope)) return false
    return restorer.value.names.includes(name) || restorer.value.prefixes.some(p => name.startsWith(p))
  })
  // A hook that assigns `api` or `api.x` a new value, or empties `api`, gives every test a fresh `api.x` and
  // `api[k]`. One that only puts a value back (`api.x = original`) leaves the answer that value carries.
  // Replay leaves a put-back live only when it came after every renewal at or above it, so only a put-back
  // between the renewal and the name brings back an old value.
  const holderRenewed = (hook: Hook, name: string) => [...hook.renews].some(r => isHolderOrDescendant(name, r)
    && ![...hook.putBacks].some(p => isHolderOrDescendant(name, p) && isHolderOrDescendant(p, r)))
  // A reset or restore clears a queued one-shot answer; a hook that only sets an answer does not.
  // `scope` is the test's: the hook must name the mock that test names.
  const keeps = (hook: Hook, name: string, once: boolean, scope: number) =>
    hook.resetsAll || restoredBy(hook, name, scope)
    || (sameMock(name, hook.scope, scope) && (holderRenewed(hook, name) || hook.resets.has(name) || (!once && hook.sureSets.has(name))))
  const before = tests.map(t => applicable(t.scope, 'before'))
  const after = tests.map(t => applicable(t.scope, 'after'))
  // The answer `from` leaves is gone before `to` runs when `from`'s afterEach or `to`'s beforeEach clears
  // it. `setter`, the hook that left the answer, does not clear it.
  const cleared = (from: number, to: number, name: string, once: boolean, setter?: Hook) =>
    after[from].some(h => h !== setter && keeps(h, name, once, tests[from].scope))
    || before[to].some(h => keeps(h, name, once, tests[to].scope))
  // Whether an answer test `from` is left with reaches test `to`.
  const reaches = (from: number, to: number, name: string, once: boolean, setter?: Hook) =>
    to !== from && !(!once && tests[to].sets.has(name)) && !cleared(from, to, name, once, setter)

  // A reset or restorer clears a mock a test put on a holder but leaves it there: only a reassignment undoes it,
  // of that holder with any value, or of its root with a new one (`api = saved` may be the same object).
  const undoes = (hook: Hook, name: string, scope: number) => sameMock(name, hook.scope, scope)
    && (hook.reassigns.has(name) || holderRenewed(hook, name))

  const carried = new Set<string>()
  tests.forEach((test, i) => {
    for (const name of test.sets) if (tests.some((_t, j) => reaches(i, j, name, false))) carried.add(name)
    for (const name of test.queues) if (tests.some((_t, j) => reaches(i, j, name, true))) carried.add(name)
    for (const name of test.replaces) {
      if ([...test.restores].some(r => isHolderOrDescendant(name, r))) continue
      if (tests.some((other, j) => j !== i && !other.replaces.has(name)
        && !after[i].some(h => undoes(h, name, test.scope)) && !before[j].some(h => undoes(h, name, other.scope)))) carried.add(name)
    }
  })
  // A one-shot answer an afterEach queues, or a beforeEach answer set only sometimes, is left behind by
  // each test the hook covers.
  for (const hook of hooks) {
    const answers: [string, boolean][] = hook.kind === 'after'
      ? [...hook.queues].map(n => [n, true])
      : [...hook.sets].filter(n => !hook.sureSets.has(n)).map(n => [n, false])
    tests.forEach((test, i) => {
      if (!chain(test.scope).includes(hook.scope)) return
      for (const [name, once] of answers) if (tests.some((_t, j) => reaches(i, j, name, once, hook))) carried.add(name)
    })
  }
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

/** The source a relative import of test file `rel` names, or undefined when no file answers it. */
function readImported(rel: string, specifier: string): string | undefined {
  const base = join(WEBSITE, dirname(rel), specifier)
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, join(base, 'index.ts'), join(base, 'index.tsx')]) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return readFileSync(candidate, 'utf8')
  }
  return undefined
}

const frozen = (baseline as { files: Record<string, string[]> }).files

describe('carried mock answers', () => {
  const found = new Map<string, string[]>()
  for (const rel of testFiles()) {
    const source = readFileSync(join(WEBSITE, rel), 'utf8')
    if (!SETTER_CALL.test(source)) continue
    const carried = carriedMockAnswers(source, rel, specifier => readImported(rel, specifier))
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

describe('carriedMockAnswers credit', () => {
  const header = "import { api } from '../api/client'\n"
  const persistent = "vi.mocked(api.listInstances).mockResolvedValue({ instances: [] })"
  const two = (first: string, second = 'render()') => `it('one', () => { ${first} })\nit('two', () => { ${second} })\n`

  it.each([
    ['after an early return', 'beforeEach(() => { if (skip) return; vi.resetAllMocks() })'],
    ['after an early throw', "beforeEach(() => { if (skip) throw new Error('x'); vi.resetAllMocks() })"],
    ['under an if', 'beforeEach(() => { if (enabled) vi.resetAllMocks() })'],
    ['in a callback the hook may not call', 'beforeEach(() => { later(() => { vi.resetAllMocks() }) })'],
    ['in a helper after its early return', 'function reset() { if (skip) return; vi.mocked(api.listInstances).mockReset() }\nbeforeEach(() => { reset() })'],
  ])('flags an answer whose reset sits %s', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}\n${two(persistent)}`)).toEqual(['api.listInstances'])
  })

  it('keeps an answer reset after a branch that does not exit', () => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { if (enabled) setup(); vi.resetAllMocks() })\n${two(persistent)}`)).toEqual([])
  })

  it('flags an answer set on a mock a test table hands in', () => {
    expect(carriedMockAnswers(`${header}
it.each([[api.listInstances]])('sets %s', (fn) => { vi.mocked(fn).mockResolvedValue({ instances: [] }) })
it('reads', () => { render() })
`)).toEqual(['fn'])
  })

  it.each([
    ['mockThrow', "vi.mocked(api.listInstances).mockThrow(new Error('down'))"],
    ['mockReturnThis', 'vi.mocked(api.listInstances).mockReturnThis()'],
    ['mockThrowOnce', "vi.mocked(api.listInstances).mockThrowOnce(new Error('down'))"],
  ])('flags an answer set with %s', (_label, line) => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { vi.clearAllMocks() })\n${two(line)}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['mockThrow', 'vi.mocked(api.listInstances).mockThrow(x)'],
    ['mockThrowOnce', 'vi.mocked(api.listInstances).mockThrowOnce(x)'],
    ['mockReturnThis', 'vi.mocked(api.listInstances).mockReturnThis()'],
    ['a mock stored on a holder', 'api.listInstances = vi.fn()'],
    ['a typed mock stored on a holder', 'api.listInstances = vi.fn<() => number>()'],
    ['a local mock stored on a holder', "it('installs', () => { const local = vi.fn(() => 1); api.listInstances = local })"],
    ['a spy', "vi.spyOn(api, 'listInstances')"],
  ])('scans a file whose only answer is %s', (_label, line) => {
    expect(SETTER_CALL.test(line)).toBe(true)
  })

  it('flags a one-shot answer an afterEach queues for the test after it', () => {
    expect(carriedMockAnswers(`${header}afterEach(() => { vi.mocked(api.listInstances).mockResolvedValueOnce({ instances: [] }) })
${two('render()')}`)).toEqual(['api.listInstances'])
  })

  it('flags an answer a beforeEach sets only under a condition', () => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { if (flag) { ${persistent} } })\n${two('render()')}`)).toEqual(['api.listInstances'])
  })

  it('keeps an answer an unconditional beforeEach sets for every test', () => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { ${persistent} })\n${two('render()')}`)).toEqual([])
  })

  it('credits each describe with its own restorer of the same name', () => {
    expect(carriedMockAnswers(`${header}
describe('a', () => { const restore = captureMockDefaults(other); beforeEach(restore); ${two(persistent)} })
describe('b', () => { const restore = captureMockDefaults(api); beforeEach(restore); it('reads', () => { render() }) })
`)).toEqual(['api.listInstances'])
  })

  it('flags an answer on a mock that shadows the one a hook resets', () => {
    expect(carriedMockAnswers(`${header}const write = vi.fn()
beforeEach(() => { write.mockReset() })
describe('inner', () => { const write = vi.fn(); ${two('write.mockResolvedValue(1)')} })
`)).toEqual(['write'])
  })

  it.each([
    ['through a local', 'const local = vi.fn(); api.listInstances = local; local.mockResolvedValue(1)'],
    ['directly', 'api.listInstances = vi.fn(async () => 1)'],
  ])('flags a test\'s own mock stored on a shared holder %s', (_label, line) => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { vi.clearAllMocks() })\n${two(line)}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['resets every mock', 'beforeEach(() => { vi.resetAllMocks() })'],
    ['restores the defaults', 'const restore = captureMockDefaults(api)\nbeforeEach(restore)'],
  ])('flags a test\'s own mock on a shared holder when a hook only %s', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['in a helper', 'function seed() { api.listInstances = vi.fn() }\nbeforeEach(() => { seed() })'],
    ['through an alias', 'function seed() { const m = vi.mocked(api); m.listInstances = vi.fn() }\nbeforeEach(() => { seed() })'],
    ['as a whole holder', 'beforeEach(() => { api = { listInstances: vi.fn() } })'],
  ])('keeps a test\'s own mock on a holder a hook reassigns %s', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual([])
  })

  it('keeps a test\'s own mock stored on a holder a hook reassigns', () => {
    expect(carriedMockAnswers(`${header}beforeEach(() => { api.listInstances = vi.fn() })\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual([])
  })

  it.each([
    ['every time', 'install()'],
    ['only sometimes', 'if (flag) install()'],
    ['through a local', 'installLocal()'],
    ['through a helper of a helper', 'mount()'],
  ])('flags a mock a helper the test calls %s stores on a shared holder', (_label, call) => {
    const helpers = 'function install() { api.listInstances = vi.fn(async () => 1) }\n'
      + 'function installLocal() { const local = vi.fn(); api.listInstances = local }\n'
      + 'function mount() { install() }\n'
    expect(carriedMockAnswers(`${header}${helpers}beforeEach(() => { vi.resetAllMocks() })\n${two(call)}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['the same helper', 'mount()', 'mount()'],
    ['the helper and the helper it calls', 'mount()', 'install()'],
  ])('keeps a mock every test stores on a holder through %s', (_label, first, second) => {
    const helpers = 'function install() { api.listInstances = vi.fn(async () => 1) }\nfunction mount() { install() }\n'
    expect(carriedMockAnswers(`${header}${helpers}${two(first, second)}`)).toEqual([])
  })

  it('follows helpers that call each other without looping', () => {
    const helpers = 'function a() { b(); api.listInstances = vi.fn() }\nfunction b() { a() }\n'
    expect(carriedMockAnswers(`${header}${helpers}${two('b()')}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['in the hook', 'beforeEach(() => { for (const k of Object.keys(api)) delete api[k] })'],
    ['in a helper the hook calls', 'function wipe() { for (const key of Object.keys(api)) { delete api[key] } }\nbeforeEach(() => { wipe() })'],
    ['by forEach in the hook', 'beforeEach(() => { Object.keys(api).forEach(k => delete api[k]) })'],
    ['by forEach with a function callback', 'beforeEach(() => { Object.keys(api).forEach(function (k) { delete api[k] }) })'],
  ])('keeps a test\'s own mock on a holder emptied %s', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual([])
  })

  it.each([
    ['only sometimes', 'beforeEach(() => { if (flag) for (const k of Object.keys(api)) delete api[k] })'],
    ['by another holder\'s keys', 'beforeEach(() => { for (const k of Object.keys(other)) delete api[k] })'],
    ['by forEach over another holder\'s keys', 'beforeEach(() => { Object.keys(other).forEach(k => delete api[k]) })'],
    ['by forEach whose callback does more', 'beforeEach(() => { Object.keys(api).forEach(k => { delete api[k]; other() }) })'],
  ])('flags a test\'s own mock on a holder emptied %s', (_label, hook) => {
    expect(carriedMockAnswers(`${header}${hook}\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual(['api.listInstances'])
  })

  it.each([
    ['in a finally', 'const local = vi.fn(); api.listInstances = local; try { render() } finally { api.listInstances = undefined }'],
    ['in onTestFinished', 'const original = api.listInstances; onTestFinished(() => { api.listInstances = original }); api.listInstances = vi.fn()'],
    ['by putting back the whole holder', 'onTestFinished(() => { api = saved }); api.listInstances = vi.fn()'],
  ])('keeps a test\'s own mock on a holder the test puts back %s', (_label, body) => {
    expect(carriedMockAnswers(`${header}${two(body)}`)).toEqual([])
  })

  it.each([
    ['in a finally after an early return', 'api.listInstances = vi.fn(); try { render() } finally { if (done) return; api.listInstances = undefined }'],
    ['in a finally under a condition', 'api.listInstances = vi.fn(); if (flag) { try { render() } finally { api.listInstances = undefined } }'],
    ['in a catch', 'api.listInstances = vi.fn(); try { render() } catch { api.listInstances = undefined }'],
    ['with another new mock', 'api.listInstances = vi.fn(); try { render() } finally { api.listInstances = vi.fn() }'],
    ['with its own new mock', 'const local = vi.fn(); api.listInstances = vi.fn(); try { render() } finally { api.listInstances = local }'],
    ['in a callback onTestFinished may skip', 'api.listInstances = vi.fn(); onTestFinished(() => { if (flag) api.listInstances = undefined })'],
    ['in an onTestFinished under a condition', 'api.listInstances = vi.fn(); if (flag) onTestFinished(() => { api.listInstances = undefined })'],
    ['on another holder', 'api.listInstances = vi.fn(); onTestFinished(() => { api.other = undefined })'],
  ])('flags a test\'s own mock on a holder put back %s', (_label, body) => {
    expect(carriedMockAnswers(`${header}${two(body)}`)).toEqual(['api.listInstances'])
  })

  describe('a holder an imported helper reassigns', () => {
    const setup = [
      'export let bridge: { setPanelSize: () => void }',
      'export let quiet = 0',
      'let hidden = {}',
      'const saved = bridge',
      'let current',
      'export function installBridge() { bridge = { setPanelSize: vi.fn() } }',
      'export function resetCase() { quiet = 1; installBridge() }',
      'export function maybeInstall(flag: boolean) { if (flag) return; installBridge() }',
      'export function deep() { resetCase() }',
      'export function hide() { hidden = {} }',
      'export function putBack() { bridge = saved }',
      'export function renewThenPutBack() { bridge = { setPanelSize: vi.fn() }; bridge = saved }',
      'export function installFresh() { const m = vi.fn(); bridge = m }',
      'export function installLiteral() { const m = { setPanelSize: vi.fn() }; bridge = m }',
      'export function installMocked() { const m = vi.fn(); bridge = vi.mocked(m) }',
      'export function install(m) { bridge = m }',
      'export function installCurrent() { current = { setPanelSize: vi.fn() }; bridge = current }',
      'export function installMade() { const { m } = make(); bridge = m }',
      'export const run = (installBridge: () => void) => installBridge()',
      'export function runBlock(installBridge: () => void) { installBridge() }',
    ].join('\n')
    const read = (specifier: string) => specifier === './setup' ? setup : undefined
    const store = 'bridge.setPanelSize = vi.fn(() => 1)'
    const file = (imports: string, hook: string) => `import { ${imports} } from './setup'\n${hook}\n${two(store)}`

    it.each([
      ['itself', 'bridge, installBridge', 'beforeEach(() => { installBridge() })'],
      ['through a function of its module', 'bridge, resetCase', 'beforeEach(() => { resetCase() })'],
      ['under a local name', 'bridge, resetCase as fresh', 'beforeEach(() => { fresh() })'],
      ['in an afterEach', 'bridge, installBridge', 'afterEach(() => { installBridge() })'],
      ['that assigns a new mock it holds in a local', 'bridge, installFresh', 'beforeEach(() => { installFresh() })'],
      ['that assigns a new holder it holds in a local', 'bridge, installLiteral', 'beforeEach(() => { installLiteral() })'],
      ['that assigns a new mock through vi.mocked', 'bridge, installMocked', 'beforeEach(() => { installMocked() })'],
      ['that assigns the value it is handed', 'bridge, install', 'beforeEach(() => { install({ setPanelSize: vi.fn() }) })'],
      ['that assigns a module-level let it gave a new holder', 'bridge, installCurrent', 'beforeEach(() => { installCurrent() })'],
      ['that assigns a local it destructures from a factory', 'bridge, installMade', 'beforeEach(() => { installMade() })'],
    ])('keeps a test\'s own mock on it when the hook calls the helper %s', (_label, imports, hook) => {
      expect(carriedMockAnswers(file(imports, hook), 'x.test.tsx', read)).toEqual([])
    })

    it.each([
      ['with nothing to read the module', 'bridge, installBridge', 'beforeEach(() => { installBridge() })', () => undefined],
      ['only under a condition', 'bridge, installBridge', 'beforeEach(() => { if (flag) installBridge() })', read],
      ['after the helper\'s early return', 'bridge, maybeInstall', 'beforeEach(() => { maybeInstall(true) })', read],
      ['two levels down', 'bridge, deep', 'beforeEach(() => { deep() })', read],
      ['for a holder of another name', 'bridge, hide', 'beforeEach(() => { hide() })', read],
      ['that puts a saved value back', 'bridge, putBack', 'beforeEach(() => { putBack() })', read],
      ['that calls a parameter named like a module function', 'bridge, run', 'beforeEach(() => { run(() => {}) })', read],
      ['whose block calls a parameter named like a module function', 'bridge, runBlock', 'beforeEach(() => { runBlock(() => {}) })', read],
    ])('flags a test\'s own mock on it when the hook calls the helper %s', (_label, imports, hook, reader) => {
      expect(carriedMockAnswers(file(imports, hook), 'x.test.tsx', reader)).toEqual(['bridge.setPanelSize'])
    })

    it('drops an imported helper renewal that the helper puts back', () => {
      const source = file('bridge, renewThenPutBack', 'beforeEach(() => { renewThenPutBack() })')
        .replace(store, 'bridge.setPanelSize.mockResolvedValue(1)')
      expect(carriedMockAnswers(source, 'x.test.tsx', read)).toEqual(['bridge.setPanelSize'])
    })

    it('flags an answer the hook renews before an imported helper puts the holder back', () => {
      const source = file('bridge, putBack', 'beforeEach(() => { bridge = { setPanelSize: vi.fn() }; putBack() })')
        .replace(store, 'bridge.setPanelSize.mockResolvedValueOnce(1)')
      expect(carriedMockAnswers(source, 'x.test.tsx', read)).toEqual(['bridge.setPanelSize'])
    })

    it('credits an imported helper renewal after an imported helper puts the holder back', () => {
      const source = file('bridge, putBack, installBridge', 'beforeEach(() => { putBack(); installBridge() })')
        .replace(store, 'bridge.setPanelSize.mockResolvedValueOnce(1)')
      expect(carriedMockAnswers(source, 'x.test.tsx', read)).toEqual([])
    })

    it('reads the exported lets each function assigns, in order', () => {
      // `deep` reaches `resetCase`'s own `quiet` but not the `bridge` it gets one call further down.
      expect(Object.fromEntries(moduleReassigns(setup))).toEqual({
        installBridge: [{ kind: 'renew', name: 'bridge' }],
        resetCase: [{ kind: 'renew', name: 'quiet' }, { kind: 'renew', name: 'bridge' }],
        deep: [{ kind: 'renew', name: 'quiet' }],
        putBack: [{ kind: 'putBack', name: 'bridge' }],
        renewThenPutBack: [{ kind: 'renew', name: 'bridge' }, { kind: 'putBack', name: 'bridge' }],
        installFresh: [{ kind: 'renew', name: 'bridge' }],
        installLiteral: [{ kind: 'renew', name: 'bridge' }],
        installMocked: [{ kind: 'renew', name: 'bridge' }],
        install: [{ kind: 'renew', name: 'bridge' }],
        installCurrent: [{ kind: 'renew', name: 'bridge' }],
        installMade: [{ kind: 'renew', name: 'bridge' }],
      })
    })
  })

  describe('a hook that puts the original mock back on its holder', () => {
    const saved = 'const original = api.listInstances\nconst savedApi = api\nconst defaults = vi.mocked(api)\n'
    const once = 'vi.mocked(api.listInstances).mockResolvedValueOnce({ instances: [] })'

    it.each([
      ['a persistent answer', 'beforeEach(() => { api.listInstances = original })', persistent],
      ['a one-shot answer', 'beforeEach(() => { api.listInstances = original })', once],
      ['through vi.mocked', 'beforeEach(() => { vi.mocked(api).listInstances = original })', persistent],
      ['as vi.mocked of the original', 'beforeEach(() => { api.listInstances = vi.mocked(original) })', persistent],
      ['read off a saved holder', 'beforeEach(() => { api.listInstances = defaults.listInstances })', persistent],
      ['with a setter chain on the original', 'beforeEach(() => { api.listInstances = vi.mocked(original).mockClear() })', persistent],
      ['as the whole holder', 'beforeEach(() => { api = savedApi })', persistent],
      ['in a helper the hook calls', 'function putBack() { api.listInstances = original }\nbeforeEach(() => { putBack() })', persistent],
      ['in an afterEach', 'afterEach(() => { api.listInstances = original })', persistent],
      ['after it resets the mock', 'beforeEach(() => { vi.mocked(api.listInstances).mockReset(); api.listInstances = original })', persistent],
      ['after it sets the answer', `beforeEach(() => { ${persistent}; api.listInstances = original })`, persistent],
    ])('flags %s it never clears', (_label, hook, answer) => {
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(answer)}`)).toEqual(['api.listInstances'])
    })

    it.each([
      ['a renewed holder', 'beforeEach(() => { api.listInstances = vi.fn(); api.listInstances = original })'],
      ['a renewed descendant of a restored holder', 'beforeEach(() => { api.listInstances = vi.fn(); api = savedApi })'],
      ['a reset descendant of a restored holder', 'beforeEach(() => { vi.mocked(api.listInstances).mockReset(); api = savedApi })'],
      ['an emptied restored holder', 'beforeEach(() => { for (const key of Object.keys(api)) delete api[key]; api = savedApi })'],
      ['through a same-file helper', 'function renewThenPutBack() { api.listInstances = vi.fn(); api.listInstances = original }\nbeforeEach(() => { renewThenPutBack() })'],
      ['a renewed root of the restored holder', 'beforeEach(() => { api = { listInstances: vi.fn() }; api.listInstances = original })'],
      ['an emptied root of the restored holder', 'beforeEach(() => { for (const key of Object.keys(api)) delete api[key]; api.listInstances = original })'],
    ])('flags an answer after %s is put back', (_label, hook) => {
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(once)}`)).toEqual(['api.listInstances'])
    })

    it('flags a renewal before a same-file helper puts the mock back', () => {
      const hook = 'function putBack() { api.listInstances = original }\nbeforeEach(() => { api.listInstances = vi.fn(); putBack() })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(once)}`)).toEqual(['api.listInstances'])
    })

    it('credits a renewal after a same-file helper puts the mock back', () => {
      const hook = 'function putBack() { api.listInstances = original }\nbeforeEach(() => { putBack(); api.listInstances = vi.fn() })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(once)}`)).toEqual([])
    })

    it('credits a renewal of the root after a put-back below it', () => {
      const hook = 'beforeEach(() => { api.listInstances = original; api = { listInstances: vi.fn() } })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(once)}`)).toEqual([])
    })

    it('credits a renewal of a part after the root is put back', () => {
      const hook = 'beforeEach(() => { api = savedApi; api.ns = { list: vi.fn() } })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two('vi.mocked(api.ns.list).mockResolvedValue(1)')}`)).toEqual([])
    })

    it('flags a renewal of a part before the root is put back', () => {
      const hook = 'beforeEach(() => { api.ns = { list: vi.fn() }; api = savedApi })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two('vi.mocked(api.ns.list).mockResolvedValue(1)')}`)).toEqual(['api.ns.list'])
    })

    it('credits a renewal after a put-back', () => {
      const hook = 'beforeEach(() => { api.listInstances = original; api.listInstances = vi.fn() })'
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(once)}`)).toEqual([])
    })

    it('flags a queued answer when a hook renews its holder, puts the mock back, then sets a default', () => {
      const source = `${header}const original = api.x
beforeEach(() => { api = { x: vi.fn() }; api.x = original; api.x.mockReturnValue(0) })
${two('api.x.mockReturnValueOnce(1)')}`
      expect(carriedMockAnswers(source)).toEqual(['api.x'])
    })

    it('credits a persistent answer when that hook sets a default', () => {
      const source = `${header}const original = api.x
beforeEach(() => { api = { x: vi.fn() }; api.x = original; api.x.mockReturnValue(0) })
${two('api.x.mockReturnValue(1)')}`
      expect(carriedMockAnswers(source)).toEqual([])
    })

    it.each([
      ['and resets it', 'beforeEach(() => { api.listInstances = original; vi.mocked(api.listInstances).mockReset() })'],
      ['and resets every mock', 'beforeEach(() => { api.listInstances = original; vi.resetAllMocks() })'],
      ['and sets the answer again', `beforeEach(() => { api.listInstances = original; ${persistent} })`],
    ])('keeps an answer when the hook puts the mock back %s', (_label, hook) => {
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(persistent)}`)).toEqual([])
    })

    it.each([
      ['after the put-back', 'beforeEach(() => { api.listInstances = original; vi.mocked(original).mockReset() })'],
      ['as the put-back value', 'beforeEach(() => { api.listInstances = vi.mocked(original).mockReset() })'],
    ])('flags a reset through the saved alias %s, on purpose: resets are matched by the holder path', (_label, hook) => {
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(persistent)}`)).toEqual(['api.listInstances'])
    })

    it('keeps an answer a hook only resets', () => {
      expect(carriedMockAnswers(`${header}beforeEach(() => { vi.mocked(api.listInstances).mockReset() })\n${two(persistent)}`)).toEqual([])
    })

    it.each([
      ['a new mock', 'api.listInstances = vi.fn()'],
      ['a new mock it holds in a local', 'const fresh = vi.fn(); api.listInstances = fresh'],
      ['nothing', 'api.listInstances = undefined'],
      ['a factory\'s mock', 'api.listInstances = makeMock()'],
      ['a new whole holder', 'api = { listInstances: vi.fn() }'],
      ['a factory\'s mock it holds in a local', 'const m = makeMock(); api.listInstances = m'],
      ['a new whole holder it holds in a local', 'const m = { listInstances: vi.fn() }; api = m'],
      ['a new mock through vi.mocked', 'const fresh = vi.fn(); api.listInstances = vi.mocked(fresh)'],
      ['an arrow function', 'api.listInstances = async () => ({ instances: [] })'],
      ['a function expression', 'api.listInstances = function () { return 1 }'],
      ['a local it gives a value after declaring it', 'let m; m = vi.fn(); api.listInstances = m'],
      ['a property of a new holder it holds in a local', 'const mocks = { listInstances: vi.fn() }; api.listInstances = mocks.listInstances'],
      ['one of two values', 'api.listInstances = flag ? makeMock() : other'],
      ['a fallback value', 'api.listInstances = other ?? vi.fn()'],
      ['a local it destructures from a factory', 'const { listInstances } = makeApiMocks(); api.listInstances = listInstances'],
      ['a local it destructures from an array', 'const [m] = [vi.fn()]; api.listInstances = m'],
      ['a function it declares', 'function fake() { return 1 }; api.listInstances = fake'],
      ['a local it gives a new value after a saved one', 'let m = api.listInstances; m = vi.fn(); api.listInstances = m'],
      ['vi.mocked of a local holding a new mock', 'const f = vi.fn(); const m = vi.mocked(f); api.listInstances = m'],
      ['a name the file does not declare', 'api.listInstances = other'],
      ['a value read off an undeclared holder', 'api.listInstances = defaults.listInstances'],
      ['a value read off this', 'api.listInstances = this.mock'],
    ])('keeps an answer when the hook assigns the holder %s', (_label, assign) => {
      expect(carriedMockAnswers(`${header}beforeEach(() => { ${assign} })\n${two(persistent)}`)).toEqual([])
    })

    it.each([
      ['in the hook', 'let listMock\nbeforeEach(() => { listMock = vi.fn(); api.listInstances = listMock })'],
      ['in a same-file helper', 'let listMock\nfunction install() { listMock = vi.fn(); api.listInstances = listMock }\nbeforeEach(() => { install() })'],
      ['declared after the hook', 'beforeEach(() => { listMock = vi.fn(); api.listInstances = listMock })\nlet listMock'],
    ])('keeps an answer when a module-level let given a new mock %s is put on the holder', (_label, hook) => {
      expect(carriedMockAnswers(`${header}${hook}\n${two(persistent)}`)).toEqual([])
      expect(carriedMockAnswers(`${header}${hook}\n${two(once)}`)).toEqual([])
    })

    it('flags a put-back of a saved copy declared after the hook', () => {
      const hook = 'beforeEach(() => { api.listInstances = original })\nconst original = api.listInstances'
      expect(carriedMockAnswers(`${header}${hook}\n${two(persistent)}`)).toEqual(['api.listInstances'])
    })

    it('flags a put-back of a saved copy a nested describe can see', () => {
      const hook = "describe('inner', () => { beforeEach(() => { api.listInstances = original }); TESTS })"
      expect(carriedMockAnswers(`${header}${saved}${hook.replace('TESTS', two(persistent))}`)).toEqual(['api.listInstances'])
    })

    it.each([
      ['a local', 'beforeEach(() => { const original = vi.fn(); api.listInstances = original })'],
      ['a parameter of a helper', 'function setMock(original) { api.listInstances = original }\nbeforeEach(() => { setMock(vi.fn()) })'],
    ])('keeps an answer when %s shadows the saved copy', (_label, hook) => {
      expect(carriedMockAnswers(`${header}${saved}${hook}\n${two(persistent)}`)).toEqual([])
    })

    it('keeps an answer when a nested describe shadows the saved copy with a new mock', () => {
      const hook = "describe('inner', () => { const original = vi.fn(); beforeEach(() => { api.listInstances = original }); TESTS })"
      expect(carriedMockAnswers(`${header}${saved}${hook.replace('TESTS', two(persistent))}`)).toEqual([])
    })

    it('keeps an answer when the hook calls a helper that assigns the holder the value it is handed', () => {
      const hook = 'function setMock(fn) { api.listInstances = fn }\nbeforeEach(() => { setMock(vi.fn()) })'
      expect(carriedMockAnswers(`${header}${hook}\n${two(persistent)}`)).toEqual([])
    })

    it('flags an answer an outer test sets through a helper of the helper a nested hook calls', () => {
      const helpers = `function seed() { ${persistent} }\nfunction setup() { seed() }\n`
      const inner = "describe('inner', () => { beforeEach(setup)\nit('a', () => { render() }) })\n"
      expect(carriedMockAnswers(`${header}${helpers}${inner}${two('setup()')}`)).toEqual(['api.listInstances'])
    })

    it('keeps a test\'s own mock on a holder the hook puts the original back on', () => {
      expect(carriedMockAnswers(`${header}${saved}beforeEach(() => { api.listInstances = original })\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual([])
    })

    it('flags a test\'s own mock on a holder whose saved root the hook puts back', () => {
      // `savedApi` may be the very object the test stored its mock on.
      expect(carriedMockAnswers(`${header}${saved}beforeEach(() => { api = savedApi })\n${two('api.listInstances = vi.fn(async () => 1)')}`)).toEqual(['api.listInstances'])
    })
  })

  it('names an alias only inside the function that declares it', () => {
    const helper = 'function seed() { const m = vi.mocked(api); m.listInstances.mockReset() }\n'
    const tests = "const m = { listInstances: vi.fn() }\nit('one', () => { m.listInstances.mockReturnValue(1) })\nit('two', () => { render() })\n"
    expect(carriedMockAnswers(`${header}${helper}beforeEach(() => { seed() })\n${tests}`)).toEqual(['m.listInstances'])
  })

  it.each([
    ['queues a one-shot answer in an afterEach', 'function b() { vi.mocked(api.listInstances).mockResolvedValueOnce(1) }', 'afterEach'],
    ['sets an answer under a condition in a beforeEach', 'function b() { if (flag) vi.mocked(api.listInstances).mockResolvedValue(1) }', 'beforeEach'],
  ])('flags an answer a helper of a hook\'s helper %s', (_label, inner, hook) => {
    expect(carriedMockAnswers(`${header}${inner}\nfunction a() { b() }\n${hook}(() => { a() })\n${two('render()')}`)).toEqual(['api.listInstances'])
  })

  it('flags an answer a beforeEach sets through an alias only under a condition', () => {
    const hook = 'beforeEach(() => { const m = vi.mocked(api); if (flag) m.listInstances.mockResolvedValue(1) })'
    expect(carriedMockAnswers(`${header}${hook}\n${two('render()')}`)).toEqual(['api.listInstances'])
  })
})
