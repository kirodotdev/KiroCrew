/**
 * No module re-exports with `export * from`.
 *
 * website/AGENTS.md and code-style.md "Frontend facades": a split file's facade
 * re-exports each owner with an explicit `export { … } from` list, never
 * `export *`. A star re-export publishes every owner export the facade never
 * offered and drops the owner's default export, and the per-facade owners
 * tests pin names, not the statement shape.
 *
 * No marker tells a facade from any other module (a facade's own test may be
 * `X.owners.test.tsx`, `X.ownership.test.ts` or in `src/test/`), so this scans
 * every non-test module and keeps the existing non-facade uses on a list that
 * only shrinks. `export * as ns from` names one binding and stays legal.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'

const SRC = join(__dirname, '..')

/** Modules that are not split facades and re-export a whole module on purpose. */
const KNOWN_STAR_REEXPORTS = new Set([
  // The app SDK's public surface is its protocol types plus the hooks.
  'app-sdk/index.ts',
  // Language bundles that extend the i18n entry point with every export it has.
  'i18n/all.ts',
  'i18n/lazy.ts',
])

function sourceModules(): string[] {
  return readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => /\.tsx?$/.test(p) && !/\.d\.ts$/.test(p))
    .filter(p => !/\.test\.tsx?$/.test(p) && !p.startsWith('test/') && !p.includes('__mocks__/'))
    .sort()
}

/** The `export * from '…'` statements in *source*, as `line: text`. */
function starReexports(source: string, name = 'module.ts'): string[] {
  if (!/export\s*\*/.test(source)) return []
  const file = ts.createSourceFile(name, source, ts.ScriptTarget.Latest, true)
  return file.statements
    .filter(s => ts.isExportDeclaration(s) && s.exportClause === undefined && s.moduleSpecifier)
    .map(s => `${file.getLineAndCharacterOfPosition(s.getStart()).line + 1}: ${s.getText()}`)
}

describe('no export * re-exports', () => {
  const found = new Map<string, string[]>()
  for (const rel of sourceModules()) {
    const hits = starReexports(readFileSync(join(SRC, rel), 'utf8'), rel)
    if (hits.length) found.set(rel, hits)
  }

  it('no module outside the known list re-exports with export *', () => {
    const offenders = [...found].filter(([rel]) => !KNOWN_STAR_REEXPORTS.has(rel))
    expect(
      offenders.map(([rel, hits]) => `src/${rel} ${hits.join('; ')}`),
      'Re-export with an explicit list: export { a, b } from "./Owner" '
        + '(export type { … } from for types). See code-style.md "Frontend facades".',
    ).toEqual([])
  })

  it('every module on the known list still has one, so the list only shrinks', () => {
    expect([...KNOWN_STAR_REEXPORTS].filter(rel => !found.has(rel))).toEqual([])
  })

  it('the scan sees a star re-export and ignores the legal shapes', () => {
    const planted = [
      "export * from './Owner'",
      "export * as ns from './Other'",
      "export { a } from './Third'",
      '// export * from "./commented"',
      "const text = 'export * from nothing'",
    ].join('\n')
    expect(starReexports(planted)).toEqual(["1: export * from './Owner'"])
  })
})
