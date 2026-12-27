/**
 * Settings -> Browser names the browser whose Allow prompt waits, in the status line
 * and on the button, with one string per browser because a name inflects ("d’Edge",
 * "Edge'de"). Nothing else ties a
 * pair together, so in every hand-written catalog the Edge string is the Chrome
 * string with only the browser's name changed. The generated pseudolocale is
 * skipped.
 */
import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const AUTHORED = SUPPORTED_LANGUAGES.filter(l => !l.devOnly).map(l => l.code)
const KEYS = ['waiting_allow_desc', 'go_allow']

function strings(lang: string): Record<string, string | undefined> {
  return (CATALOGS[lang].translation.pages as Record<string, Record<string, Record<string, string>>>)
    .settings.browserPanel
}

/** The string with the name and what inflects with it (a suffix, French "de ") cut out. */
const nameless = (text: string | undefined, name: string) =>
  text?.replace(new RegExp(`(?:de |d’)?${name}\\S*`, 'g'), '·')

describe('Settings -> Browser Chrome and Edge strings', () => {
  it.each(AUTHORED)('%s has an Edge twin beside each Chrome string', lang => {
    const s = strings(lang)
    for (const key of KEYS) {
      expect(s[key], key).toContain('Chrome')
      expect(s[`${key}_edge`], `${key}_edge`).toContain('Edge')
      expect(nameless(s[`${key}_edge`], 'Edge'), `${key}_edge`).toBe(nameless(s[key], 'Chrome'))
    }
  })
})
