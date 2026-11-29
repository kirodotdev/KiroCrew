import { describe, it, expect } from 'vitest'
import { readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import ts from 'typescript'
import { readSource } from './readSource'

/**
 * `line-clamp-<n>` clamps only on `display: -webkit-box`, which the utility sets
 * itself. `block` sets `display: block` and comes later in the built CSS, so an
 * element carrying both is never clamped: a "two-line" description grows to its
 * full height (#41679). jsdom computes no layout, so only a static check sees it.
 *
 * A class list is one string, or a template's literal chunks together with any one
 * string inside a `${…}` hole. Only `block`, the utility these sites used, is
 * checked; tokens match whole, so `inline-block` is not read as `block`, and
 * `line-clamp-none` (which sets `display: block` itself) is not a clamp.
 */

const WEBSITE_ROOT = join(__dirname, '..', '..')
const SRC = join(WEBSITE_ROOT, 'src')

/** Built-in app sites left for the app's own change (#41679). Each must still be an
 *  offender, so a fixed one is dropped from here and scanned again. */
const NOT_YET_FIXED = new Set([
  'src/apps/code-review-sage/components/PrPickList.tsx',
  'src/apps/issue-radar/components/DepsSection.tsx',
  'src/apps/issue-radar/components/IssueDetail.tsx',
])

const repoRelative = (file: string) => relative(WEBSITE_ROOT, file).replaceAll('\\', '/')

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap(entry => {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) return entry === 'test' || entry === 'node_modules' ? [] : walk(full)
    return /\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry) ? [full] : []
  })
}

const tokens = (text: string) => text.split(/\s+/).filter(Boolean)
const blocksAClamp = (list: string[]) =>
  list.includes('block') && list.some(t => t.startsWith('line-clamp-') && t !== 'line-clamp-none')

function stringsIn(node: ts.Node): string[] {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return [node.text]
  const out: string[] = []
  node.forEachChild(child => { out.push(...stringsIn(child)) })
  return out
}

function offenders(files: string[], skip: ReadonlySet<string>): string[] {
  return files.flatMap(file => {
    const rel = repoRelative(file)
    if (skip.has(rel)) return []
    const text = readSource(file)
    // Only a file holding `line-clamp-` can hit, and parsing every file can outrun the 15 s test timeout.
    if (!text.includes('line-clamp-')) return []
    const sf = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
    const found: string[] = []
    const visit = (node: ts.Node) => {
      let hit = false
      if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
        hit = blocksAClamp(tokens(node.text))
      } else if (ts.isTemplateExpression(node)) {
        const fixed = [node.head.text, ...node.templateSpans.map(span => span.literal.text)].flatMap(tokens)
        const holes = node.templateSpans.flatMap(span => stringsIn(span.expression))
        hit = ['', ...holes].some(hole => blocksAClamp([...fixed, ...tokens(hole)]))
      }
      if (hit) found.push(`${rel}:${sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1}`)
      node.forEachChild(visit)
    }
    visit(sf)
    return found
  })
}

describe('line-clamp is never cancelled by block', () => {
  it('has no class list holding both block and line-clamp-<n> under website/src', () => {
    const files = walk(SRC)
    expect(files.length).toBeGreaterThan(500)
    expect(
      offenders(files, NOT_YET_FIXED),
      'Drop `block` from these class lists: `line-clamp-<n>` already sets the display it needs, '
        + 'and `block` overrides it, so the text is never clamped.',
    ).toEqual([])
  })

  it('skips only built-in app files that still carry the defect', () => {
    const skipped = walk(SRC).filter(file => NOT_YET_FIXED.has(repoRelative(file)))
    const stillBroken = new Set(offenders(skipped, new Set()).map(site => site.split(':')[0]))
    expect(stillBroken).toEqual(NOT_YET_FIXED)
  })
})
