import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { WORKER_ENTRIES, workerNoDomEntriesDevPlugin, workerNoDomEntriesPlugin } from '../../scripts/lib/workerNoDomEntries.mjs'

const root = path.resolve(__dirname, '../..')

describe('workerNoDomEntriesPlugin', () => {
  const plugin = workerNoDomEntriesPlugin({ root })

  it('sends each listed package to an entry that never reads document', () => {
    for (const id of Object.keys(WORKER_ENTRIES)) {
      const file = plugin.resolveId(id) as string
      expect(file).toBe(path.join(root, 'node_modules', id, WORKER_ENTRIES[id as keyof typeof WORKER_ENTRIES]))
      const code = readFileSync(file, 'utf8').replace(/^\s*(\/\/|\/\*|\*).*$/gm, '')
      expect(code).not.toMatch(/\bdocument\b/)
    }
  })

  it('leaves every other import to the normal resolver', () => {
    expect(plugin.resolveId('micromark')).toBeNull()
    expect(plugin.resolveId('./decode-named-character-reference')).toBeNull()
  })

  it('aliases the same entries on the dev server only, exact names only', () => {
    const dev = workerNoDomEntriesDevPlugin({ root })
    expect(dev.apply).toBe('serve')
    const alias = dev.config().resolve.alias
    for (const [id, file] of Object.entries(WORKER_ENTRIES)) {
      const entry = alias.find((a) => a.find.test(id))
      expect(entry?.replacement).toBe(path.join(root, 'node_modules', id, file))
      expect(entry?.find.test(`${id}/index.dom.js`)).toBe(false)
    }
  })
})
