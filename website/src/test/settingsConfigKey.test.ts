/**
 * Source-level ratchet: a new `SettingsToggle` / `SettingsField` passes
 * `configKey`, or says why not.
 *
 * website/AGENTS.md: pass `configKey` on every new `SettingsToggle` /
 * `SettingsField` that writes a config path, or the `<SettingRef configKey>`
 * chip degrades to a CLI popover although a toggle exists. The backend drift
 * guards and `settingRefCallSites.test.ts` catch a bad key, not a missing one.
 *
 * Whether an element writes a config path is not visible in its JSX, so an
 * element with no `configKey` prop (and no spread, which may carry one) counts
 * as unkeyed unless a `no-config-key: <reason>` comment sits in its opening tag
 * or on the line above it. Each file is held to its unkeyed count in the
 * baseline: more fails, fewer fails until the entry is lowered.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import baseline from './settingsConfigKey.baseline.json'

const SRC = join(__dirname, '..')
const ELEMENTS = new Set(['SettingsToggle', 'SettingsField'])
const WAIVER = 'no-config-key:'

/** `line: tag` for each unkeyed, unwaived `SettingsToggle` / `SettingsField` in *source*. */
function unkeyedElements(source: string, name = 'module.tsx'): string[] {
  const file = ts.createSourceFile(name, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const lines = source.split('\n')
  const found: string[] = []
  const visit = (node: ts.Node): void => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      ts.isIdentifier(node.tagName) &&
      ELEMENTS.has(node.tagName.text)
    ) {
      const keyed = node.attributes.properties.some(
        p => ts.isJsxSpreadAttribute(p) || (ts.isIdentifier(p.name) && p.name.text === 'configKey'),
      )
      const line = file.getLineAndCharacterOfPosition(node.getStart()).line
      const waived = node.getText().includes(WAIVER) || (lines[line - 1] ?? '').includes(WAIVER)
      if (!keyed && !waived) found.push(`${line + 1}: ${node.tagName.text}`)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return found
}

function unkeyedBySourceFile(): Record<string, number> {
  const counts: Record<string, number> = {}
  const files = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.endsWith('.test.tsx') && !p.startsWith('test/'))
    .sort()
  for (const rel of files) {
    const source = readFileSync(join(SRC, rel), 'utf8')
    if (!/<Settings(Toggle|Field)\b/.test(source)) continue
    const n = unkeyedElements(source, rel).length
    if (n > 0) counts[`src/${rel}`] = n
  }
  return counts
}

describe('SettingsToggle / SettingsField configKey ratchet', () => {
  const counts = unkeyedBySourceFile()
  const pinned = baseline as Record<string, number>

  it('no file adds an unkeyed SettingsToggle or SettingsField', () => {
    const grown = Object.entries(counts)
      .filter(([file, n]) => n > (pinned[file] ?? 0))
      .map(([file, n]) => `${file}: ${n} unkeyed (baseline ${pinned[file] ?? 0})`)
    expect(
      grown,
      'Pass configKey="<config.path>" when the control writes a config path; otherwise put '
        + `a "${WAIVER} <reason>" comment in its opening tag or on the line above (website/AGENTS.md).`,
    ).toEqual([])
  })

  it('a file that keyed or removed one lowers its baseline entry', () => {
    const shrunk = Object.entries(pinned)
      .filter(([file, n]) => (counts[file] ?? 0) < n)
      .map(([file, n]) => `${file}: ${counts[file] ?? 0} unkeyed (baseline ${n})`)
    expect(shrunk, 'Lower the entry in src/test/settingsConfigKey.baseline.json (delete it at 0).').toEqual([])
  })

  it('the scan sees an unkeyed element and honours a key, a spread and a waiver', () => {
    const source = [
      '<SettingsToggle label="a" checked onChange={f} />',
      '<SettingsToggle label="b" configKey="agent.x" checked onChange={f} />',
      '<SettingsField label="c" {...rest}><input /></SettingsField>',
      '<SettingsField label="d" /* no-config-key: browser-local preference */><input /></SettingsField>',
      '{/* no-config-key: session state, not config */}',
      '<SettingsToggle label="e" checked onChange={f} />',
      '<SettingsSelect label="f" value="x" options={[]} onChange={f} />',
      '<SettingsField label="g"><input /></SettingsField>',
    ].map(line => `<>${line}</>`).join('\n')
    expect(unkeyedElements(source)).toEqual(['1: SettingsToggle', '8: SettingsField'])
  })
})
