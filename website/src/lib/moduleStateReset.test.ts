/**
 * Every `__reset…ForTests` seam in `src/` runs before each test.
 *
 * integration/setup.ts runs the resets registered with `moduleStateReset`, so a seam
 * that is defined but never registered leaves its module state to carry from one test
 * into the next, and a test then passes or fails by the order it runs in. The scan
 * reads each file's syntax tree: a seam is a function, an arrow assigned to a const,
 * or a class or object method named `__reset…ForTests`; a const that only re-exports
 * another object's seam (`= controller.__resetForTests`) is covered where that seam is
 * defined. Each seam must be named in a `registerModuleStateReset(...)` call in the
 * same file, once per definition, unless `NOT_RUN_BEFORE_EACH_TEST` lists it.
 */
import { describe, expect, it, vi } from 'vitest'
import { readdirSync } from 'node:fs'
import { join, relative, resolve, sep } from 'node:path'
import ts from 'typescript'

import { readSource } from '../test/readSource'
import { autoConnectDue, noteAutoConnectFailed } from './connectBackoff'
import { registerModuleLoadStateReset, runModuleStateResets, settleInThisTest, testResetGeneration } from './moduleStateReset'

const SRC = resolve(__dirname, '..')
const SEAM = /^__reset\w*ForTests$/

/**
 * Seams left to the tests that call them themselves: one that takes a module away
 * from the state it reaches at load, so running it before every test would break the
 * tests that rely on that state, or one in an adopted app's wheel copy.
 */
const NOT_RUN_BEFORE_EACH_TEST: ReadonlyMap<string, string> = new Map([
  ['api/staleOwnerSignal.ts: __resetStaleOwnerHandlerForTests',
    'detaches the re-auth handler api/client installs when it loads'],
  // An adopted app's wheel copy changes only after its app repository does (PR Hygiene).
  ['apps/dev-fleet/DevFleetPage.tsx: __resetDevFleetNoticesForTests',
    'adopted app: register it in KiroCrewCaptain/kirocrew-app-dev-fleet first'],
])

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(path)
    return /\.tsx?$/.test(entry.name) && !/\.(test|stories)\.tsx?$/.test(entry.name) ? [path] : []
  })
}

function seamName(name: ts.Node | undefined): string | null {
  return name && (ts.isIdentifier(name) || ts.isPrivateIdentifier(name)) && SEAM.test(name.text) ? name.text : null
}

function isAliasOfAnotherSeam(init: ts.Expression | undefined): boolean {
  return !!init && ts.isPropertyAccessExpression(init) && SEAM.test(init.name.text)
}

/** The seams `source` defines that no `registerModuleStateReset` call in it names. */
function unregisteredSeams(fileName: string, source: string): string[] {
  const file = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true)
  const defined = new Map<string, number>()
  const registered = new Map<string, number>()
  const count = (into: Map<string, number>, name: string) => into.set(name, (into.get(name) ?? 0) + 1)
  const visit = (node: ts.Node): void => {
    if ((ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) && node.body) {
      const name = seamName(node.name)
      if (name) count(defined, name)
    } else if (ts.isVariableDeclaration(node) && !isAliasOfAnotherSeam(node.initializer)) {
      const name = seamName(node.name)
      if (name) count(defined, name)
    } else if (ts.isPropertyAssignment(node) && node.initializer
      && (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))) {
      const name = seamName(node.name)
      if (name) count(defined, name)
    } else if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)
      && node.expression.text === 'registerModuleStateReset') {
      const named = new Set<string>()
      const collect = (arg: ts.Node): void => {
        const name = ts.isIdentifier(arg) ? seamName(arg) : ts.isPropertyAccessExpression(arg) ? seamName(arg.name) : null
        if (name) named.add(name)
        ts.forEachChild(arg, collect)
      }
      node.arguments.forEach(collect)
      for (const name of named) count(registered, name)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return [...defined].filter(([name, times]) => (registered.get(name) ?? 0) < times).map(([name]) => name)
}

describe('the registry', () => {
  it('puts a module-load registry back to its first-run content, dropping what tests added', () => {
    const entries = ['at-load']
    registerModuleLoadStateReset(() => [...entries], (atLoad) => { entries.splice(0, entries.length, ...atLoad) })
    runModuleStateResets()
    entries.push('from-a-test')
    runModuleStateResets()
    expect(entries).toEqual(['at-load'])
  })

  it('settles work for the test that started it, and never for a later one', async () => {
    const chained = vi.fn()
    let finish!: (v: string) => void
    void settleInThisTest(new Promise<string>((resolve) => { finish = resolve })).then(chained)
    runModuleStateResets()
    finish('late')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(chained).not.toHaveBeenCalled()
    await expect(settleInThisTest(Promise.resolve('now'))).resolves.toBe('now')
  })

  it('moves the generation on each run, so work started before a run can tell it is stale', () => {
    const startedIn = testResetGeneration()
    runModuleStateResets()
    expect(testResetGeneration()).not.toBe(startedIn)
  })
})

describe('module state a test leaves behind', () => {
  it('a test records a failed auto-connect', () => {
    noteAutoConnectFailed('crew-a', 0)
    expect(autoConnectDue('crew-a', 1)).toBe(false)
  })

  it('the next test in the file starts with no record', () => {
    expect(autoConnectDue('crew-a', 1)).toBe(true)
  })
})

describe('every __reset…ForTests seam is registered', () => {
  it('reports a seam of each shape that is not registered, and only those', () => {
    const source = [
      'export function __resetQueueForTests(): void { queue.length = 0 }',
      'export const __resetCacheForTests = (): void => { cache.clear() }',
      'export const __resetForTests: () => void = controller.__resetForTests',
      'class Store { __resetForTests(): void { this.rows.clear() } }',
      'const memory = { __resetMemoryForTests() { seen.clear() } }',
      'interface Resettable { __resetForTests(): void }',
      'export function __resetDoneForTests(): void { done = false }',
      'registerModuleStateReset(__resetDoneForTests)',
    ].join('\n')
    expect(unregisteredSeams('fixture.ts', source).sort()).toEqual([
      '__resetCacheForTests', '__resetForTests', '__resetMemoryForTests', '__resetQueueForTests',
    ])
  })

  it('counts a registration per definition, through a wrapper or a property access', () => {
    const source = [
      'function make() {',
      '  function __resetForTests(): void { map.clear() }',
      '  registerModuleStateReset(__resetForTests)',
      '}',
      'class Store { __resetForTests(): void { this.rows.clear() } }',
      'export const store = new Store()',
      'registerModuleStateReset(() => store.__resetForTests())',
      'export function __resetTwiceForTests(): void {}',
    ].join('\n')
    expect(unregisteredSeams('fixture.ts', source)).toEqual(['__resetTwiceForTests'])
  })

  it('finds no unregistered seam under src/', () => {
    const files = sourceFiles(SRC).filter((path) => readSource(path).includes('ForTests'))
    const seamFiles = files.filter((path) => /__reset\w*ForTests/.test(readSource(path)))
    // A scan that finds only a few seam files has stopped reaching the tree.
    expect(seamFiles.length).toBeGreaterThan(40)
    const unregistered = files.flatMap((path) =>
      unregisteredSeams(path, readSource(path)).map((name) => `${relative(SRC, path).split(sep).join('/')}: ${name}`))
    expect(unregistered.filter((seam) => !NOT_RUN_BEFORE_EACH_TEST.has(seam))).toEqual([])
    // A listed seam that is gone, or registered after all, leaves the list.
    expect([...NOT_RUN_BEFORE_EACH_TEST.keys()].filter((seam) => !unregistered.includes(seam))).toEqual([])
  })
})
