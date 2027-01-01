/**
 * Every "Learn more" of a Settings page opens a guide that is shipped, at a heading that is in it,
 * and the dashboard guide explains each row under the heading of the page the row is on.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const PAGES = resolve(__dirname, '../pages')
const GUIDES = resolve(__dirname, '../../../src/kiro_crew/docs')

const LINKS = ['.', 'settings'].flatMap(dir =>
  readdirSync(resolve(PAGES, dir))
    .filter(name => name.endsWith('.tsx') && !name.includes('.test.'))
    .flatMap(name =>
      [...readFileSync(resolve(PAGES, dir, name), 'utf8').matchAll(/<SettingsLearnMore doc="([^"]+)"/g)]
        .map(match => [name, match[1]] as const)))

describe('guide links on Settings pages', () => {
  it('finds them', () => {
    expect(LINKS.length).toBeGreaterThan(8)
  })

  it.each(LINKS)('%s opens %s', (_name, doc) => {
    const [file, anchor] = doc.split('#')
    const anchors = readFileSync(resolve(GUIDES, file), 'utf8').split('\n')
      .filter(line => line.startsWith('#'))
      .map(line => line.replace(/^#+ /, '').toLowerCase().replace(/[^a-z0-9 -]/g, '').replaceAll(' ', '-'))
    if (anchor) expect(anchors).toContain(anchor)
    else expect(anchors.length).toBeGreaterThan(0)
  })

  it('explains each row under its own page', () => {
    const tabs = new Map<string, string[]>()
    const { settings } = JSON.parse(readFileSync(resolve(GUIDES, 'settings-registry.generated.json'), 'utf8')) as { settings: { label: string; tab: string }[] }
    for (const { label, tab } of settings) tabs.set(label, [...(tabs.get(label) ?? []), tab])
    const guide = readFileSync(resolve(GUIDES, 'dashboard.md'), 'utf8')
    const section = guide.slice(guide.indexOf('#### What each setting does'), guide.indexOf('### Customize'))
    let page = ''
    let checked = 0
    const elsewhere: string[] = []
    for (const line of section.split('\n')) {
      if (line.startsWith('##### ')) page = line.slice(6).toLowerCase()
      const label = line.startsWith('- **') ? line.slice(4, line.indexOf('**:')) : ''
      const own = tabs.get(label)
      if (!own) continue
      checked++
      if (!own.includes(page)) elsewhere.push(`${label}: ${page}, not ${own.join(', ')}`)
    }
    expect(elsewhere).toEqual([])
    expect(checked).toBeGreaterThan(100)
  })
})
