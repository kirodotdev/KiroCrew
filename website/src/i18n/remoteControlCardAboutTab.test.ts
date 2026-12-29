/**
 * The Remote Control card sends the person to the Tunnel tile. That tile moved
 * from the Overview page to Settings, on the About tab, so the line names that
 * tab with the label the same catalog gives it. The generated pseudolocale
 * accents each value on its own, so it is skipped.
 */
import { describe, expect, it } from 'vitest'
import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))
type Tree = { [key: string]: Tree | string }
const at = (code: string, path: string) => path.split('.').reduce<Tree | string>((node, key) => (node as Tree)[key], CATALOGS[code].translation as unknown as Tree)

describe('the Remote Control card, when it is not connected', () => {
  it.each(Object.keys(CATALOGS).filter(code => !GENERATED.has(code)))('%s: names the About tab as its own label does', code => {
    expect(at(code, 'pages.settings.remoteControlCard.not_connected')).toContain(`→ ${at(code, 'settings.tabs.about.label') as string}`)
  })
})
