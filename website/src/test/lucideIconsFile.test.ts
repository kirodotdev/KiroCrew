/** The icon file the build writes for the `widgets` skill's lint (scripts/lib/lucideIconsFile.mjs). */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { icons } from 'lucide-react'
import { lucideExportMap } from '../../scripts/lib/lucideDeepImports.mjs'
import { lucideIconsFile } from '../../scripts/lib/lucideIconsFile.mjs'
import { iconNodeFor, pascalIconName } from '../lib/widgetIcons'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const barrel = readFileSync(`${root}/node_modules/lucide-react/dist/esm/lucide-react.js`, 'utf8')
const file = JSON.parse(lucideIconsFile(icons, lucideExportMap(barrel))) as Record<string, [string, Record<string, string>][]>

describe('lucideIconsFile', () => {
  it('holds every icon the frame can draw, under the name a widget writes', () => {
    expect(Object.keys(file)).toHaveLength(Object.keys(icons).length)
    for (const name of Object.keys(file)) expect(Object.prototype.hasOwnProperty.call(icons, pascalIconName(name))).toBe(true)
    expect(file['triangle-alert']).toBeDefined()
    expect(file['loader-circle']).toBeDefined()
  })

  it('holds the same path list the frame inlines, without React keys', () => {
    for (const [name, node] of Object.entries(file)) {
      const frame = iconNodeFor(icons, name)
      expect(frame).not.toBeNull()
      const expected = frame!.map(([tag, attrs]) => [
        tag,
        Object.fromEntries(Object.entries(attrs).filter(([key]) => key !== 'key').map(([key, value]) => [key, String(value)])),
      ])
      expect(node).toEqual(expected)
    }
  })
})
