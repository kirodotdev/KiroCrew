/**
 * rum.ts is the public build's telemetry SHIM: every entry point must stay
 * callable and must do nothing observable. The contract worth pinning is
 * exactly that — no throw for any argument shape, and `getRum()` returning
 * null so a call site's `getRum()?.x` guard short-circuits instead of reaching
 * a live client.
 *
 * Return values alone cannot show that: a `fetch()` or a loaded client inside
 * `initRum` still returns undefined. So the last test reads the module's source
 * and pins that it imports nothing and calls nothing
 * (docs/system-specs/oss-fork-boundaries.md: rum.ts is an inert no-op stub; keep it
 * inert).
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import { initRum, recordEvent, recordSessionStart, getRum } from '../rum'

/** Each import, call or construction in *source*, as `line: text`. */
function activeNodes(source: string): string[] {
  const file = ts.createSourceFile('rum.ts', source, ts.ScriptTarget.Latest, true)
  const found: string[] = []
  const visit = (node: ts.Node): void => {
    if (
      ts.isImportDeclaration(node) ||
      ts.isImportEqualsDeclaration(node) ||
      ts.isCallExpression(node) ||
      ts.isNewExpression(node) ||
      ts.isTaggedTemplateExpression(node) ||
      (ts.isExportDeclaration(node) && node.moduleSpecifier !== undefined)
    ) {
      const line = file.getLineAndCharacterOfPosition(node.getStart()).line + 1
      found.push(`${line}: ${node.getText().split('\n')[0]}`)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return found
}

describe('rum telemetry shim', () => {
  it('initRum accepts a version and returns undefined', () => {
    expect(initRum('9.9.9-zzq')).toBeUndefined()
    // Safe to call repeatedly — no init guard to trip.
    expect(initRum('9.9.9-zzq')).toBeUndefined()
  })

  it('recordEvent swallows any event type and payload', () => {
    expect(recordEvent('qqz_event', { zz: 1, nested: { q: [1, 2] } })).toBeUndefined()
    expect(recordEvent('', {})).toBeUndefined()
  })

  it('recordSessionStart accepts a full status object and a retry count', () => {
    expect(recordSessionStart({
      owner_id_hash: 'zzq-hash',
      version: '9.9.9-zzq',
      os_type: 'zzos',
      arch: 'zzarch',
      cpu_count: 4,
      mem_total_gb: 8,
      platform: 'zzplat',
    }, 2)).toBeUndefined()
  })

  it('recordSessionStart works with an empty status and the default retry count', () => {
    expect(recordSessionStart({})).toBeUndefined()
  })

  it('getRum returns null so optional-chained call sites short-circuit', () => {
    expect(getRum()).toBeNull()
  })

  it('rum.ts imports nothing and calls nothing', () => {
    const source = readFileSync(join(__dirname, '..', 'rum.ts'), 'utf8')
    expect(activeNodes(source)).toEqual([])
  })

  it('the source scan reports an import, a call and a re-export', () => {
    const planted = [
      "import { x } from './x'",
      "export * from './y'",
      'export function initRum(): void { fetch("/t"); new Image() }',
    ].join('\n')
    expect(activeNodes(planted)).toEqual([
      "1: import { x } from './x'",
      "2: export * from './y'",
      '3: fetch("/t")',
      '3: new Image()',
    ])
  })
})
