/**
 * The Local preview origins label has to match what the gateway does with the list.
 *
 * The Preview tab frames only the listed origins, and the agent's `browser` tool
 * opens a loopback address only when its `host:port` is listed. The row has no
 * other text, so the label may not call the list preview-only: an entry also widens what Kiro's browser can open.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'

const LABEL = ['pages', 'settings', 'browserPanel', 'origins_label']

function label(lang: string): string {
  let node: unknown = (CATALOGS as Record<string, { translation: unknown }>)[lang]?.translation
  for (const part of LABEL) node = (node as Record<string, unknown> | undefined)?.[part]
  if (typeof node !== 'string' || node.trim() === '') throw new Error(`missing ${LABEL.join('.')} in ${lang}`)
  return node
}

describe('Local preview origins copy matches gateway behavior', () => {
  it('says the agent’s browser can open the listed addresses too', () => {
    const copy = label('en')
    expect(copy).toMatch(/Preview tab and Kiro’s browser$/)
    expect(copy).not.toMatch(/\bonly\b/)
  })
})
