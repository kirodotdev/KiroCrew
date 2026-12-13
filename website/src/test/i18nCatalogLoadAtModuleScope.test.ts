/**
 * A test that needs every catalog loads them at module scope, never first inside a test.
 *
 * `i18n/catalogs` (and `i18n/all`, which imports it) pulls ~12 MB of locale JSON
 * through Vite's transform the first time a run asks for it. That takes seconds, and
 * on cores shared with other work it passed the 15 s `testTimeout`, so a test whose
 * own body made the first `await import()` of either module timed out under load
 * while passing alone. At module scope the same cost is paid
 * while the file is collected, where no per-test timeout applies; a re-import after
 * `vi.resetModules()` then only re-evaluates the transformed modules.
 *
 * So an `import()` of either module inside a function is allowed only in a file that
 * also imports one of them at module scope.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import ts from 'typescript'

import { readSource } from './readSource'

const SRC = resolve(__dirname, '..')
const WEBSITE = resolve(SRC, '..')
const ALL_CATALOG_MODULES = new Set([join(SRC, 'i18n', 'all'), join(SRC, 'i18n', 'catalogs')])

/** The extensions Vite strips when it resolves a specifier, `.js` naming a `.ts` file included. */
const SCRIPT_EXTENSION = /\.(m?[jt]sx?)$/

const MENTIONS_CATALOG_MODULE = /['"`][^'"`]*\/(all|catalogs)(\.m?[jt]sx?)?['"`]/

const rel = (file: string) => relative(WEBSITE, file).split('\\').join('/')

function testFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : testFiles(path)
    return /\.test\.tsx?$/.test(entry.name) ? [path] : []
  })
}

/** Resolves a specifier the way `vite.config.ts` does: relative, or through its `@` -> `src` alias. */
function loadsEveryCatalog(file: string, specifier: string): boolean {
  const target = specifier.startsWith('@/') ? join(SRC, specifier.slice(2))
    : specifier.startsWith('.') ? resolve(dirname(file), specifier)
      : null
  return target !== null && ALL_CATALOG_MODULES.has(target.replace(SCRIPT_EXTENSION, ''))
}

/** Every import of the all-catalog modules in `file`, split by where it runs. */
function catalogImports(file: string, source: string): { moduleScope: number; inFunction: number[] } {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true)
  const found = { moduleScope: 0, inFunction: [] as number[] }
  const visit = (node: ts.Node, insideFunction: boolean) => {
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)
      && !node.importClause?.isTypeOnly && loadsEveryCatalog(file, node.moduleSpecifier.text)) {
      found.moduleScope += 1
    }
    if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      const [arg] = node.arguments
      if (arg && ts.isStringLiteralLike(arg) && loadsEveryCatalog(file, arg.text)) {
        if (insideFunction) found.inFunction.push(sf.getLineAndCharacterOfPosition(node.getStart()).line + 1)
        else found.moduleScope += 1
      }
    }
    ts.forEachChild(node, (child) => visit(child, insideFunction || ts.isFunctionLike(node)))
  }
  visit(sf, false)
  return found
}

/**
 * The in-test load sites of a file that never loads the catalogs at module scope.
 *
 * shortcut: only a direct specifier of `i18n/all` or `i18n/catalogs` is seen; a test that
 * imports another module which itself imports them is not. Upgrade to a module-graph walk
 * if such a test ever times out the same way.
 */
function firstLoadsInsideATest(file: string, source: string): number[] {
  // Parsing every test file with the compiler takes longer than a test's timeout,
  // so only files that name either module are parsed.
  if (!MENTIONS_CATALOG_MODULE.test(source)) return []
  const { moduleScope, inFunction } = catalogImports(file, source)
  return moduleScope === 0 ? inFunction : []
}

describe('the all-catalog modules load at module scope in tests', () => {
  it('counts a module-scope import and an import inside a test apart', () => {
    const file = join(SRC, 'i18n', 'example.test.ts')
    const source = [
      "import './catalogs'",
      "const top = await import('./all')",
      "it('x', async () => { await import('./all'); await import('./languages') })",
    ].join('\n')

    expect(catalogImports(file, source)).toEqual({ moduleScope: 2, inFunction: [3] })
  })

  it.each([
    ['a bare relative specifier', "'../i18n/all'"],
    ['a .ts extension', "'../i18n/catalogs.ts'"],
    ['a .js extension', "'../i18n/all.js'"],
    ['the @ alias', "'@/i18n/all'"],
    ['a template literal', '`../i18n/all`'],
  ])('flags an in-test load written with %s', (_form, specifier) => {
    const file = join(SRC, 'test', 'example.test.ts')
    const source = `it('x', async () => { await import(${specifier}) })`

    expect(firstLoadsInsideATest(file, source)).toEqual([1])
  })

  it('finds no test whose first load of every catalog runs inside a test', () => {
    const offenders = [join(SRC), join(WEBSITE, 'integration')].flatMap(testFiles).flatMap((file) => {
      return firstLoadsInsideATest(file, readSource(file)).map((line) => `${rel(file)}:${line}`)
    })

    expect(
      offenders,
      'import `i18n/all` (or `i18n/catalogs`) at module scope in these files, '
        + 'so the first catalog load is not charged to one test\'s timeout',
    ).toEqual([])
  })
})
