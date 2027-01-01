/**
 * The Local preview origins label has to match what the gateway does with the list.
 *
 * The Preview tab frames only the listed origins, and the agent's `browser` tool
 * opens a loopback address only when its `host:port` is listed. The row has no
 * other text, so the label may not call the list preview-only: an entry also widens what Kiro's browser can open.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'

const LABEL = 'pages.settings.browserPanel.origins_label'

function copyOf(lang: string, key: string): string {
  let node: unknown = (CATALOGS as Record<string, { translation: unknown }>)[lang]?.translation
  for (const part of key.split('.')) node = (node as Record<string, unknown> | undefined)?.[part]
  if (typeof node !== 'string' || node.trim() === '') throw new Error(`missing ${key} in ${lang}`)
  return node
}

describe('Local preview origins copy matches gateway behavior', () => {
  it('says the agent’s browser can open the listed addresses too', () => {
    const copy = copyOf('en', LABEL)
    expect(copy).toMatch(/Preview tab and Kiro’s browser$/)
    expect(copy).not.toMatch(/\bonly\b/)
  })

  it.each(Object.keys(CATALOGS).filter(lang => lang !== 'en-XA'))('sends the Preview tab’s reader to that row by the names on the page (%s)', lang => {
    const group = `${copyOf(lang, 'pages.settings.browserPanel.title')} → ${copyOf(lang, 'pages.settings.browserPanel.more_title')} → `
    const row = copyOf(lang, LABEL).toLowerCase()
    for (const key of ['no_origins_yet', 'loopback_not_allowed_body']) {
      const [, name] = copyOf(lang, `components.webPreviewPanel.${key}`).split(group)
      expect(name, `${key} names ${group}`).toBeTruthy()
      // Two words are enough to find the row; a suffix or a full stop may follow them.
      const shown = name.toLowerCase()
      const shared = [...shown].findIndex((_, i) => !row.includes(shown.slice(0, i + 1)))
      expect(shared, `${key}: "${name}" starts with the row's own words`).toBeGreaterThan(3)
    }
  })
})
